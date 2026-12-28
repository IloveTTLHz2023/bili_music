#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""K 歌辅助：B 站找伴奏（背景音乐） + 本地快速消音（声道相消）生成伴奏。

接口（app.py 路由）：
  GET  /api/karaoke/find/<key>     按歌名在 B 站搜「歌名 + 伴奏」
  POST /api/karaoke/strip/<key>    ffmpeg 中置相消生成 *.m4a 伴奏（缓存到 karaoke/）
  GET  /api/karaoke/audio/<key>    以 Range 方式播放生成的伴奏
"""
import io
import os
import re
import json
import time
import math
import shutil
import threading
import subprocess
import urllib.parse
import sys

import app
import paths

# 关键：pythonw 无控制台环境下启动 ffmpeg 若不带 CREATE_NO_WINDOW，会反复申请新的控制台，
# 若干次之后子进程会直接以 rc=5 退出（stderr 为空）。固定用无窗口方式启动。
NO_WIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

BASE = paths.RESOURCE_DIR if paths.IS_FROZEN else paths.SOURCE_DIR
KDIR = paths.dir('karaoke')
os.makedirs(KDIR, exist_ok=True)

FFMPEG_CACHE = None
_MEM = {}
_MEM_LOCK = threading.RLock()
_KEY_LOCKS = {}


def _key_lock(key):
    with _MEM_LOCK:
        lk = _KEY_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _KEY_LOCKS[key] = lk
        return lk


def _safe_key(key):
    return re.sub(r'[^0-9A-Za-z_\-]', '_', key or 'x')


def find_ffmpeg():
    global FFMPEG_CACHE
    if FFMPEG_CACHE and os.path.exists(FFMPEG_CACHE):
        return FFMPEG_CACHE
    cands = [
        os.environ.get('FFMPEG'),
        paths.resource_path('ffmpeg.exe') if paths.IS_FROZEN else '',
        os.path.normpath(os.path.join(paths.SOURCE_DIR, '..', 'tools', 'ffmpeg.exe')),
        os.path.join(paths.SOURCE_DIR, 'ffmpeg.exe'),
        shutil.which('ffmpeg'),
    ]
    for c in cands:
        if c and os.path.exists(c):
            FFMPEG_CACHE = c
            return c
    return None


# ----------------------------------------------------------------------------
# 找伴奏（B 站搜索）
# ----------------------------------------------------------------------------
_ACCOMP_RE = re.compile(r'伴奏|消音|去人声|无人声|无和声|instrumental|off\s*vocal|karaoke|纯享|纯音乐|伴唱', re.I)
_BAD_TITLE_RE = re.compile(r'教学|教程|吉他谱|钢琴谱|指法|简谱|吉他弹唱|指弹|翻弹|演奏|串烧|合集|慢速|变速|加速|升调|降调|片段|试听|铃声|手机铃声|钢琴版|吉他版|八音盒|卡林巴|尤克里里|口琴|古筝|架子鼓|鼓谱|鼓版', re.I)
_GOOD_TITLE_RE = re.compile(r'原版|官方|高音质|无损|纯伴奏|高质量|完整版|hi-?res|完整伴奏|原声伴奏', re.I)


def _squash(s):
    return re.sub(r'[\s\-_.,，。!！?？/\\|·~～&+*（）()【】\[\]《》「」『』:：;；\'"“”‘’]', '', (s or '').lower())


def _title_rel(title, song):
    """搜索结果标题与歌名的相关度：整串命中最好；否则歌名里的词至少命中 2/3"""
    nt = _squash(title)
    ns = _squash(song)
    if not ns or not nt:
        return False
    if ns in nt:
        return True
    toks = [t for t in re.split(r'[\s\-_.,，。!！?？/\\|·~～&+*（）()【】\[\]《》「」『』:：;；]+', (song or '').lower()) if len(t) >= 2]
    if len(toks) >= 2:
        hit = sum(1 for t in toks if _squash(t) and _squash(t) in nt)
        return hit >= max(2, int(math.ceil(len(toks) * 0.66)))
    return False


def _parse_dur(v):
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v or '').strip()
    if not s:
        return 0
    if ':' in s:
        try:
            parts = [int(float(x)) for x in s.split(':')]
            out = 0
            for p in parts:
                out = out * 60 + p
            return out
        except Exception:
            return 0
    try:
        return int(float(s))
    except Exception:
        return 0


def _fix_cover(u):
    u = u or ''
    if u.startswith('//'):
        return 'https:' + u
    if u.startswith('http://'):
        return 'https://' + u[7:]
    return u


def _bold(song):
    return (song or '').replace('&', '%26')


def find_accomp(item, q=None):
    import lyrics as lyrmod
    key = item.get('key') or item.get('bvid') or ''
    cache_key = 'find:%s:%s' % (key, q or '')
    with _MEM_LOCK:
        ent = _MEM.get(cache_key)
        if ent and time.time() - ent[0] < 1500:
            return ent[1]

    cands = lyrmod.extract_song_candidates(item.get('title') or '', item.get('upper') or '')
    song = (q or '').strip() or (cands[0] if cands else '') or (item.get('title') or '')[:24]
    if not song:
        return {'ok': False, 'error': '无法从标题识别歌名，可以稍后手动在 B 站搜索'}
    queries = [song + ' 伴奏', song + ' 消音', song + ' 纯享']
    op, _ = app.build_opener(app.full_cookie())
    own_bv = item.get('bvid') or ''
    it_dur = _parse_dur(item.get('duration'))
    seen = {}
    hits = []
    for qi, kw in enumerate(queries):
        u = ('https://api.bilibili.com/x/web-interface/search/type?search_type=video&keyword=%s&page=1'
             % urllib.parse.quote(kw))
        j = app.jget(op, u)
        if j.get('code') != 0:
            if qi == 0:
                return {'ok': False, 'error': 'B 站搜索失败：%s' % (j.get('message') or j.get('code'))}
            continue
        for x in ((j.get('data') or {}).get('result') or []):
            bv = (x.get('bvid') or '').strip()
            if not bv or bv == own_bv or bv in seen:
                continue
            title = re.sub(r'<[^>]+>', '', x.get('title') or '')
            title = (title.replace('&amp;', '&').replace('&quot;', '"')
                     .replace('&#39;', "'").replace('&lt;', '<').replace('&gt;', '>').strip())
            dur = _parse_dur(x.get('duration'))
            if dur and (dur < 20 or dur > 1200):
                continue
            hit = bool(_ACCOMP_RE.search(title))
            rel = _title_rel(title, song)
            bad = bool(_BAD_TITLE_RE.search(title)) and not bool(re.search(r'纯伴奏|伴奏$|\(伴奏\)|（伴奏）|伴奏版', title))
            pts = 0
            if '伴奏' in title:
                pts += 30
            if hit:
                pts += 40
            if rel:
                pts += 28
            else:
                pts -= 30
            if _GOOD_TITLE_RE.search(title):
                pts += 10
            if bad:
                pts -= 26
            if it_dur and dur:
                d = abs(dur - it_dur)
                if d <= 2:
                    pts += 40
                elif d <= 4:
                    pts += 34
                elif d <= 8:
                    pts += 26
                elif d <= 15:
                    pts += 14
                elif d <= 30:
                    pts += 4
                else:
                    pts -= 20
            else:
                d = 999
            try:
                pts += min(12, int(math.log10(max(1, int(x.get('play') or 0))) * 2))
            except Exception:
                pass
            ent = {
                'bvid': bv,
                'title': title,
                'upper': x.get('author') or '',
                'duration': dur,
                'cover': _fix_cover(x.get('pic') or ''),
                'hit': hit,
                'rel': rel,
                'bad': bad,
                'ddiff': (abs(dur - it_dur) if (it_dur and dur) else None),
                'pts': pts,
            }
            seen[bv] = ent
            if hit:
                hits.append(ent)
    hits.sort(key=lambda e: e['pts'], reverse=True)
    others = sorted([e for e in seen.values() if not e['hit']], key=lambda e: e['pts'], reverse=True)
    # 优先返回 歌名相关 + 关键词命中 + 时长接近 的；其它结果仅在没有合适伴奏时垫底
    good = [e for e in hits if e.get('rel') and not e.get('bad') and (e.get('ddiff') is None or e['ddiff'] <= 25)]
    rest = [e for e in hits if e not in good]
    if len(good) >= 3:
        res = good[:10]
    else:
        res = (good + rest + others)[:10]
    out = {
        'ok': True,
        'song': song,
        'query': queries[0],
        'hits': len(hits),
        'results': res,
    }
    with _MEM_LOCK:
        _MEM[cache_key] = (time.time(), out)
    return out


# ----------------------------------------------------------------------------
# K 歌一键准备：本地消音 ↔ B 站匹配伴奏 自动回退；MV 可选原视频 / 伴奏视频
# ----------------------------------------------------------------------------
MATCH_DIR = os.path.join(KDIR, 'match')
os.makedirs(MATCH_DIR, exist_ok=True)


def _match_cache_path(key):
    return os.path.join(MATCH_DIR, _safe_key(key) + '.json')


def match_accomp(item, fresh=False):
    """挑一个「歌名对得上 + 带伴奏/消音特征 + 时长最接近 + 无教学/谱/串烧等噪声」的 B 站伴奏，
    并确认它的音频流真的能取到。结果缓存 7 天。"""
    key = item.get('key') or item.get('bvid') or ''
    cp = _match_cache_path(key)
    if not fresh:
        try:
            with open(cp, 'r', encoding='utf-8') as f:
                c = json.load(f)
            if c and c.get('bvid') and time.time() - float(c.get('ts') or 0) < 7 * 86400:
                return {'ok': True, 'best': c, 'cached': True, 'tried': 0}
        except Exception:
            pass
    res = find_accomp(item)
    if not res.get('ok'):
        return {'ok': False, 'error': res.get('error') or 'B 站搜索伴奏失败'}
    it_dur = _parse_dur(item.get('duration'))
    tried = 0
    last_err = ''
    for h in res.get('results') or []:
        if not h.get('hit') or not h.get('rel') or h.get('bad'):
            continue
        dd = h.get('ddiff')
        if it_dur and dd is not None and dd > 25:
            continue
        tried += 1
        if tried > 4:
            break
        bv = h.get('bvid') or ''
        try:
            ait = app.item_from_bvid(bv)
            if not ait:
                last_err = '伴奏稿件不可用'
                continue
            ent = app.fetch_playurl(ait)
            if not (ent and ent.get('urls')):
                last_err = '拿不到伴奏音频流'
                continue
        except Exception as e:
            last_err = str(e)[:80]
            app.log('accomp candidate unavailable:', bv, last_err)
            continue
        best = dict(h)
        best['ts'] = time.time()
        best['song'] = res.get('song') or ''
        best['cached'] = False
        try:
            with open(cp + '.tmp', 'w', encoding='utf-8') as f:
                json.dump(best, f, ensure_ascii=False)
            os.replace(cp + '.tmp', cp)
        except Exception:
            pass
        return {'ok': True, 'best': best, 'tried': tried, 'cached': False}
    err = res.get('error') or (('候选伴奏都无法播放：' + last_err) if last_err else '')
    if not err:
        err = 'B 站没有找到歌名和时长都对得上的伴奏'
    return {'ok': False, 'error': err, 'tried': tried}


def _alt_ffmpeg():
    """把 ffmpeg.exe 复制成临时目录下的一个新名字：绕开“原路径被占用/拒绝访问”(rc=5) 的情况"""
    ff = find_ffmpeg()
    if not ff:
        return None
    try:
        d = os.path.join(KDIR, '_bin')
        os.makedirs(d, exist_ok=True)
        dst = os.path.join(d, 'ff_%d_%d.exe' % (os.getpid(), int(time.time() * 1000) % 1000000))
        shutil.copy2(ff, dst)
        return dst
    except Exception as e:
        app.log('alt ffmpeg copy failed:', repr(e)[:80])
        return None


def _audio_local(item):
    r = strip_vocals(item)
    if r.get('ok'):
        return {'kind': 'local', 'url': r['url'], 'bvid': item.get('key') or '',
                'title': item.get('title') or '', 'upper': item.get('upper') or '',
                'duration': _parse_dur(item.get('duration')), 'cached': bool(r.get('cached'))}, ''
    return None, r.get('error') or '本地消音失败'


def prepare(item, audio_pref='auto', mv_pref='orig'):
    """audio_pref: auto/bili = 原版伴奏优先（本地 v3 消音兜底）；local = 本地快速消音优先；ai = AI 分离优先（bili/本地兜底）。
    mv_pref: orig = 原视频；accomp = 伴奏对应的视频（没有匹配伴奏时退回原视频）。"""
    key = item.get('key') or item.get('bvid') or ''
    audio_pref = (audio_pref or 'auto').lower()
    if audio_pref not in ('auto', 'local', 'bili', 'ai'):
        audio_pref = 'auto'
    mv_pref = (mv_pref or 'orig').lower()
    if mv_pref not in ('orig', 'accomp', 'auto'):
        mv_pref = 'orig'
    steps = []
    state = {'bili': None, 'bili_err': None, 'bili_done': False}

    def get_bili():
        if state['bili_done']:
            return state['bili']
        state['bili_done'] = True
        m = match_accomp(item)
        if m.get('ok') and m.get('best'):
            b = m['best']
            itd = _parse_dur(item.get('duration'))
            bd = b.get('duration') or 0
            state['bili'] = {
                'kind': 'bili', 'url': '/api/audio/' + b['bvid'], 'bvid': b['bvid'],
                'title': b.get('title') or '', 'upper': b.get('upper') or '',
                'duration': bd, 'score': b.get('pts'), 'cached': bool(m.get('cached')),
                'ddiff': (abs(bd - itd) if (itd and bd) else None),
            }
        else:
            state['bili_err'] = m.get('error') or '没有找到匹配的 B 站伴奏'
        return state['bili']

    if audio_pref == 'local':
        order = ['local', 'bili']
    elif audio_pref == 'ai':
        order = ['ai', 'bili', 'local']
    else:
        order = ['bili', 'local']
    audio = None
    for kind in order:
        try:
            if kind == 'ai':
                rai = strip_vocals_ai(item)
                if isinstance(rai, dict) and rai.get('ok'):
                    audio = {'kind': 'local', 'url': '/api/karaoke/aiaudio/%s' % key, 'bvid': item.get('key') or '',
                             'title': item.get('title') or '', 'upper': item.get('upper') or '',
                             'duration': _parse_dur(item.get('duration')), 'cached': bool(rai.get('cached')), 'engine': 'ai'}
                    steps.append({'stage': 'ai', 'ok': True, 'detail': '已有 AI 分离缓存' if rai.get('cached') else 'AI 人声分离完成'})
                    break
                steps.append({'stage': 'ai', 'ok': False, 'error': (rai or {}).get('error') or 'AI 分离不可用'})
            elif kind == 'local':
                a, err = _audio_local(item)
                if a:
                    audio = a
                    steps.append({'stage': 'local', 'ok': True, 'detail': '已有缓存伴奏' if a.get('cached') else '已生成保音质消音伴奏'})
                    break
                steps.append({'stage': 'local', 'ok': False, 'error': err})
            else:
                b = get_bili()
                if b:
                    audio = dict(b)
                    steps.append({'stage': 'bili', 'ok': True, 'detail': b.get('title') or ''})
                    break
                steps.append({'stage': 'bili', 'ok': False, 'error': state['bili_err']})
        except Exception as e_step:
            # 任一分支异常都视为未命中继续回退，保证基础 K 歌不断流
            try:
                app.log('karaoke prepare step %s err:' % kind, repr(e_step)[:120])
            except Exception:
                pass
            label = {'ai': 'AI 分离', 'bili': 'B 站伴奏', 'local': '本地消音'}.get(kind, kind)
            steps.append({'stage': kind, 'ok': False, 'error': '%s异常：%s' % (label, str(e_step)[:80])})
    if audio is None:
        parts = []
        for s in steps:
            if not s.get('ok'):
                label = {'ai': 'AI 分离', 'local': '本地消音', 'bili': 'B 站伴奏'}.get(s.get('stage'), s.get('stage'))
                parts.append('%s：%s' % (label, s.get('error') or '不可用'))
        return {'ok': False, 'key': key, 'steps': steps, 'audio_pref': audio_pref, 'mv_pref': mv_pref,
                'error': 'K 歌伴奏准备失败（' + '；'.join(parts) + '）'}
    # ---- MV 画面来源 ----
    mv = {'kind': 'orig', 'url': '/api/video/' + key, 'bvid': key,
          'title': item.get('title') or '', 'upper': item.get('upper') or '',
          'duration': _parse_dur(item.get('duration'))}
    if mv_pref == 'accomp':
        b = get_bili()
        if b:
            mv = {'kind': 'accomp', 'url': '/api/video/' + b['bvid'], 'bvid': b['bvid'],
                  'title': b.get('title') or '', 'upper': b.get('upper') or '',
                  'duration': b.get('duration') or 0}
        else:
            steps.append({'stage': 'mv', 'ok': False, 'error': '没有匹配到伴奏视频，MV 继续用原视频'})
    fallback = False
    if audio_pref == 'bili' and audio.get('kind') == 'local':
        fallback = True
    if audio_pref != 'bili' and audio.get('kind') == 'bili':
        fallback = True
    # 档案缓存：记录本视频伴奏/消音判断结果；下次优先走本地文件/档案直接复用，不重复跑消音
    try:
        import lyric_archive as _arc_st
        _arc_st.record_result(key, _arc_st.OP_VOCAL_STRIP, {
            'ok': True, 'source': str(audio.get('kind') or ''), 'engine': str(audio.get('engine') or ''),
            'cached': bool(audio.get('cached')), 'decision': 'ready',
        }, item=item, source='auto')
    except Exception:
        pass
    return {'ok': True, 'key': key, 'audio': audio, 'mv': mv, 'steps': steps,
            'audio_pref': audio_pref, 'mv_pref': mv_pref, 'fallback': fallback}


# ----------------------------------------------------------------------------
# 本地消音（快速声道相消）
# ----------------------------------------------------------------------------
def inst_path(key):
    return os.path.join(KDIR, 'inst_v3_%s.m4a' % _safe_key(key))


def pro_inst_path(key):
    return os.path.join(KDIR, 'inst_pro_%s.m4a' % _safe_key(key))


def serve_pro_audio(handler, key, head_only=False):
    _serve_file(handler, pro_inst_path(key), head_only)


def _try_pro_strip(item):
    """优先用 Kim_Vocal_2 ONNX 强消音（纯 CPU 4 线程低优先级），写独立 inst_pro_ 缓存，失败回退旧链不破坏播放。"""
    key = item.get('key') or item.get('bvid') or ''
    out = pro_inst_path(key)
    if os.path.exists(out) and os.path.getsize(out) > 20000:
        return {'ok': True, 'url': '/api/karaoke/proaudio/%s' % key, 'cached': True,
                'size': os.path.getsize(out), 'engine': 'pro_kim_vocal_2'}
    if os.environ.get('BM_KARAOKE_PRO_SEP', '1') == '0':
        return {'ok': False, 'error': 'pro 消音已由环境变量关闭'}
    try:
        import importlib.util as _ilu
        bp = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'karaoke_pro_bridge.py')
        if not os.path.isfile(bp):
            return {'ok': False, 'error': '缺少 karaoke_pro_bridge.py'}
        spec = _ilu.spec_from_file_location('karaoke_pro_bridge', bp)
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _ai_set_prog(key, state='running', pct=5, stage='强力 AI 消音（Kim_Vocal_2）准备音频…', model='Kim_Vocal_2')
        r = mod.run_pro_strip(item, out, ff_path=find_ffmpeg(), ua=getattr(app, 'UA', '') or '',
                              log_fn=lambda m: app.log(m), set_prog=_ai_set_prog)
        if r and r.get('ok'):
            r['url'] = '/api/karaoke/proaudio/%s' % key
            r['engine'] = 'pro_kim_vocal_2'
            _ai_set_prog(key, state='done', pct=100, stage='强力 AI 消音完成（Kim_Vocal_2）', cached=bool(r.get('cached')), finished=time.time())
            return r
        err = str((r or {}).get('error') or 'pro 消音失败')
        _ai_set_prog(key, state='error', pct=0, stage='强力消音回退常规模式', error=err[:80], finished=time.time())
        return {'ok': False, 'error': err}
    except Exception as e_p:
        try:
            app.log('pro strip bridge err (fallback):', key, repr(e_p)[:120])
        except Exception:
            pass
        return {'ok': False, 'error': 'pro 消音桥接异常：' + str(e_p)[:80]}


def strip_vocals(item):
    """用 ffmpeg pan 滤镜相消中置声道（人声通常在中间），几秒内生成伴奏并缓存"""
    key = item.get('key') or item.get('bvid') or ''
    if not re.match(r'^BV[0-9A-Za-z]{10}$', key or ''):
        return {'ok': False, 'error': '不支持的曲目'}
    _pr = _try_pro_strip(item)
    if _pr.get('ok'):
        return _pr
    out = inst_path(key)
    if os.path.exists(out) and os.path.getsize(out) > 20000:
        return {'ok': True, 'url': '/api/karaoke/audio/%s' % key, 'cached': True,
                'size': os.path.getsize(out)}
    ff = find_ffmpeg()
    if not ff:
        return {'ok': False, 'error': '本机没找到 ffmpeg，无法在本地消音'}
    lk = _key_lock(key)
    if not lk.acquire(timeout=120):
        return {'ok': False, 'error': '该曲目正在处理中，请稍等'}
    try:
        import moni_log as _ml_strip
        _ml_strip.record_task_start('strip', '本地消音生成伴奏', key=key,
                                    title=item.get('title') or key, gpu=False,
                                    detail='本地 v3 声道相消开始；key=%s' % key)
    except Exception:
        pass
    tmp = out + '.part.m4a'
    try:
        # 拿到新的音频直链（有时效）
        ent = app.fetch_playurl(item)
        urls = (ent or {}).get('urls') or []
        if not urls:
            return {'ok': False, 'error': '拿不到音频流地址'}
        err = ''
        for url in urls[:1]:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except Exception:
                    pass
            cmd = [
                ff, '-y', '-nostdin', '-hide_banner', '-loglevel', 'error',
                '-user_agent', app.UA,
                '-headers', 'Referer: https://www.bilibili.com/\r\nOrigin: https://www.bilibili.com/\r\n',
                '-i', url,
                '-vn',
                # v3 保音质消音：M/S 分频零相位 EQ 只衰减中置人声带（220Hz 以下低音与 5.6kHz 以上空气感原样保留），
                # Side 立体声场 100% 保留，线性相位不产生交叉相位抵消凹陷；AAC 256k 减少二次编码损失
                '-filter_complex',
                ('[0:a]asplit=2[M0][S0];'
                 '[M0]pan=mono|c0=0.5*c0+0.5*c1[M];'
                 '[S0]pan=mono|c0=0.5*c0-0.5*c1[S];'
                 "[M]firequalizer=gain='if(lt(f\,220)\,0\,if(lt(f\,380)\,-12*(f-220)/160\,if(lt(f\,3500)\,-12\,if(lt(f\,5600)\,-12+12*(f-3500)/2100\,0))))':zero_phase=1:delay=0.04:scale=linlog[Mq];"
                 '[Mq][S]amerge=inputs=2,pan=stereo|c0=c0+c1|c1=c0-c1,alimiter=limit=0.98:level=false[out]'),
                '-map', '[out]',
                '-c:a', 'aac', '-b:a', '256k', '-movflags', '+faststart',
                tmp,
            ]
            t0 = time.time()
            errlog = out + '.fferr.log'

            def _run(exe):
                c2 = list(cmd)
                c2[0] = exe
                try:
                    with open(errlog, 'wb') as ef:
                        pp = subprocess.run(c2, stdin=subprocess.DEVNULL, stdout=ef,
                                            stderr=ef, timeout=180, creationflags=NO_WIN)
                except subprocess.TimeoutExpired:
                    return None, ''
                tl = ''
                try:
                    tl = io.open(errlog, 'rb').read().decode('utf-8', 'replace')[-200:].strip()
                except Exception:
                    pass
                return pp.returncode, tl

            rc, tail = _run(ff)
            if rc == 5 and not tail:
                # 无输出的 rc=5：多半是 ffmpeg.exe 原路径被占用/拒绝访问，复制一份到临时目录重试
                alt = _alt_ffmpeg()
                if alt:
                    app.log('ffmpeg rc=5，改用副本重试:', alt)
                    rc, tail = _run(alt)
            if rc == 0 and os.path.exists(tmp) and os.path.getsize(tmp) > 20000:
                os.replace(tmp, out)
                try:
                    os.remove(errlog)
                except Exception:
                    pass
                app.log('vocal strip done: %s %.1fs %d bytes' % (key, time.time() - t0, os.path.getsize(out)))
                try:
                    import moni_log as _ml
                    _mb = os.path.getsize(out) / 1048576.0
                    _ml.log_event('strip', '本地消音生成伴奏',
                                  detail='「%s」本地 v3 消音完成，生成伴奏 %.2f MB，耗时 %.1fs' % (
                                      item.get('title') or key, _mb, time.time() - t0),
                                  duration_ms=(time.time() - t0) * 1000.0, files=[out], status='ok')
                    _ml.record_artifact('strip', key, item.get('title') or key, [out],
                                        extra={'source': 'local_v3', 'label': '本地消音伴奏',
                                               'url': '/api/karaoke/audio/%s' % key})
                except Exception:
                    pass
                return {'ok': True, 'url': '/api/karaoke/audio/%s' % key, 'cached': False,
                        'size': os.path.getsize(out), 'took': round(time.time() - t0, 1)}
            if rc == 5 and not tail:
                err = 'ffmpeg 无法启动（rc=5），请重启播放器服务后再试'
            else:
                err = 'ffmpeg rc=%s %s' % (rc, tail)
            app.log('ffmpeg strip failed:', err)
        return {'ok': False, 'error': '消音失败：' + (err or '未知错误')}
    except Exception as e:
        return {'ok': False, 'error': '消音失败：' + str(e)[:120]}
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        lk.release()



AI_MODEL_CACHE_DIR = os.path.join(KDIR, 'ai_models')


def ai_inst_path(key):
    return os.path.join(KDIR, 'inst_ai_%s.m4a' % _safe_key(key))


_AI_PROG = {}
_AI_PROG_LOCK = threading.RLock()

_SEP_RUNNER_CODE = (
    "import sys, logging\n"
    "mdir, work, in_wav, model_fn = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]\n"
    "logging.basicConfig(level=logging.INFO)\n"
    "from audio_separator.separator import Separator\n"
    "s = Separator(model_file_dir=mdir, output_dir=work, output_format='WAV', use_soundfile=True, log_level=logging.INFO)\n"
    "s.load_model(model_filename=model_fn)\n"
    "outs = s.separate(in_wav)\n"
    "print('SEP_OUTS:' + '|'.join([str(x) for x in (outs or [])]))\n"
)


def _ai_set_prog(key, **kw):
    with _AI_PROG_LOCK:
        ent = _AI_PROG.get(key)
        if ent is None:
            ent = {'key': key, 'started': time.time(), 'pct': 0, 'state': 'running', 'stage': ''}
            _AI_PROG[key] = ent
        ent.update(kw)
        if kw.get('state') in ('done', 'error'):
            ent['finished'] = time.time()


def get_ai_progress(key=None):
    """查询 AI 人声分离进度：指定 key 返回单个 dict，缺省返回 {key: info}（含运行中与最近 30 秒内结束的任务）。"""
    now = time.time()
    with _AI_PROG_LOCK:
        if key is not None:
            ent = _AI_PROG.get(key)
            return dict(ent) if ent else {'key': key, 'state': 'idle', 'pct': 0, 'stage': ''}
        out = {}
        for k, ent in _AI_PROG.items():
            st = ent.get('state')
            last_t = ent.get('finished') or ent.get('started') or now
            if st == 'running' or now - last_t < 30:
                out[k] = dict(ent)
        return out


def _get_ai_packs():
    """软导入 ai_packs：文件不存在、损坏或导入抛错时返回 None，绝不影响 karaoke 基础功能。"""
    try:
        import ai_packs
        return ai_packs
    except Exception as e:
        try:
            app.log('ai_packs soft import failed:', repr(e)[:120])
        except Exception:
            pass
        return None


def _has_cuda_k():
    try:
        import hw_policy
        return bool(hw_policy.has_cuda())
    except Exception:
        return True


def _sep_model_dirs_extra(mdir_hint=''):
    mdirs = []
    for d in (mdir_hint,):
        if d and isinstance(d, str):
            mdirs.append(d)
    aip = _get_ai_packs()
    if aip is not None:
        try:
            sd = getattr(aip, 'SEP_MODEL_DIR', '')
            if sd:
                mdirs.append(sd)
        except Exception:
            pass
    mdirs.extend([
        os.path.join(KDIR, 'models'),
        AI_MODEL_CACHE_DIR,
        os.path.join(paths.SOURCE_DIR, 'karaoke', 'models'),
    ])
    out, seen = [], set()
    for d in mdirs:
        try:
            if not d:
                continue
            k = os.path.normcase(os.path.abspath(d))
            if k not in seen:
                seen.add(k)
                out.append(os.path.abspath(d))
        except Exception:
            continue
    return out


def _resolve_ai_model(model_dir_hint='', model_fn_hint=''):
    """选择分离模型：优先 get_sep_runtime 建议模型与显式指定；纯 CPU 未指定时优先 MDX onnx 避免大 ckpt 卡死。"""
    mdirs = _sep_model_dirs_extra(model_dir_hint)
    # 1) 环境变量显式指定模型文件名（高级用户强制覆盖）
    forced_fn = (os.environ.get('BM_KARAOKE_AI_MODEL') or '').strip()
    if forced_fn:
        for md in mdirs:
            p = os.path.join(md, forced_fn)
            if os.path.isfile(p):
                return md, forced_fn
    # 2) get_sep_runtime 明确给出的模型与目录
    if model_dir_hint and model_fn_hint:
        p = os.path.join(model_dir_hint, model_fn_hint)
        if os.path.isfile(p):
            return model_dir_hint, model_fn_hint
    # 3) 无 CUDA 纯 CPU 默认优先 MDX onnx（BS-RoFormer ckpt 在 CPU 上极慢）
    if not _has_cuda_k():
        for md in mdirs:
            if not os.path.isdir(md):
                continue
            p_mdx = os.path.join(md, 'UVR-MDX-NET-Inst_HQ_3.onnx')
            if os.path.isfile(p_mdx):
                return md, 'UVR-MDX-NET-Inst_HQ_3.onnx'
        for md in mdirs:
            if not os.path.isdir(md):
                continue
            try:
                for fn in sorted(os.listdir(md)):
                    if fn.lower().endswith('.onnx') and os.path.isfile(os.path.join(md, fn)):
                        return md, fn
            except Exception:
                pass
    # 4) ai_packs 当前激活的分离模型 / sep_active.json
    aip = _get_ai_packs()
    if aip is not None:
        try:
            sep = aip.get_active_sep()
            if sep and sep.get('model'):
                md = sep.get('dir') or getattr(aip, 'SEP_MODEL_DIR', '') or ''
                if md and os.path.isfile(os.path.join(md, sep['model'])):
                    return md, sep['model']
        except Exception:
            pass
    for md in mdirs:
        try:
            act_p = os.path.join(md, 'sep_active.json')
            if os.path.isfile(act_p):
                with open(act_p, 'r', encoding='utf-8') as af:
                    aj = json.load(af) or {}
                fn = str(aj.get('model') or '').strip()
                ad = str(aj.get('dir') or md).strip()
                if fn and os.path.isfile(os.path.join(ad, fn)):
                    return ad, fn
        except Exception:
            pass
    # 5) 目录里现有的大模型（优先 ckpt 大模型，其次 onnx）
    for prefer_ckpt in (True, False):
        for md in mdirs:
            if not os.path.isdir(md):
                continue
            try:
                for fn in sorted(os.listdir(md)):
                    fl = fn.lower()
                    p = os.path.join(md, fn)
                    if not os.path.isfile(p):
                        continue
                    if prefer_ckpt and fl.endswith('.ckpt') and os.path.getsize(p) > 100000000:
                        return md, fn
                    if not prefer_ckpt and fl.endswith('.onnx'):
                        return md, fn
            except Exception:
                continue
    md0 = model_dir_hint if (model_dir_hint and os.path.isdir(model_dir_hint)) else (mdirs[0] if mdirs else KDIR)
    return md0, (model_fn_hint or 'UVR-MDX-NET-Inst_HQ_3.onnx')


def _ai_sep_plan():
    """统一分离执行计划。优先 ai_packs.get_sep_runtime()（与 E 约定接口），
    未安装/未就绪/接口不存在时回退本机 sep_env / audio-separator CLI；全不可用抛 RuntimeError。"""
    aip = _get_ai_packs()
    rt_err = ''
    if aip is not None:
        gr = getattr(aip, 'get_sep_runtime', None)
        if callable(gr):
            try:
                rt = gr() or {}
            except Exception as e:
                rt = {}
                rt_err = str(e)[:100]
            if isinstance(rt, dict) and rt.get('ready'):
                py = str(rt.get('python') or '').strip()
                runner = str(rt.get('runner_script') or '').strip()
                py_ok = bool(py and (os.path.isfile(py) or shutil.which(py)))
                if py_ok and runner and os.path.isfile(runner):
                    mdir_hint = str(rt.get('model_dir') or '').strip()
                    mfn_hint = str(rt.get('model_filename') or rt.get('model') or '').strip()
                    model_dir, model_fn = _resolve_ai_model(mdir_hint, mfn_hint)
                    if not os.path.isfile(os.path.join(model_dir, model_fn)):
                        raise RuntimeError('AI 分离模型文件缺失（%s），请到「✨ AI引擎」重新安装' % model_fn)
                    dev = str(rt.get('device') or '').strip()
                    if not _has_cuda_k() and dev.lower() == 'cuda':
                        dev = 'cpu'
                    return {
                        'kind': 'runner', 'python': py, 'runner_script': runner,
                        'pythonpath': [str(x) for x in (rt.get('pythonpath') or []) if x],
                        'device': dev or ('cuda' if _has_cuda_k() else 'cpu'),
                        'model_dir': model_dir, 'model_fn': model_fn,
                        'mode': str(rt.get('mode') or 'runtime'),
                    }
                if not runner or not os.path.isfile(runner):
                    rt_err = '分离运行脚本尚未就绪'
            elif isinstance(rt, dict) and rt.get('error'):
                rt_err = str(rt.get('error'))[:100]

    # 回退 1：ai_packs 管理的 venv（本机已装好的 sep_env 继续可用）
    mdir = os.path.join(KDIR, 'models')
    vpy = None
    if aip is not None:
        try:
            mdir = getattr(aip, 'SEP_MODEL_DIR', None) or mdir
            vpy = aip.sep_python_path()
            if vpy and os.path.isfile(vpy) and aip.sep_backend_ready():
                model_dir, model_fn = _resolve_ai_model(mdir, '')
                if os.path.isfile(os.path.join(model_dir, model_fn)):
                    return {'kind': 'legacy_py', 'python': vpy, 'device': ('cuda' if _has_cuda_k() else 'cpu'),
                            'model_dir': model_dir, 'model_fn': model_fn, 'mode': 'venv_legacy'}
        except Exception:
            pass

    # 回退 2：项目目录下的本地 sep_env（即使 ai_packs.py 缺失也能识别已部署环境）
    vpy_local = os.path.join(paths.SOURCE_DIR, 'sep_env', 'Scripts', 'python.exe')
    marker_local = os.path.join(paths.SOURCE_DIR, 'sep_env', '.bm_sep_ok.json')
    if os.path.isfile(vpy_local) and os.path.isfile(marker_local):
        model_dir, model_fn = _resolve_ai_model(mdir, '')
        if os.path.isfile(os.path.join(model_dir, model_fn)):
            return {'kind': 'legacy_py', 'python': vpy_local, 'device': ('cuda' if _has_cuda_k() else 'cpu'),
                    'model_dir': model_dir, 'model_fn': model_fn, 'mode': 'venv_local'}

    # 回退 3：系统已安装的 audio-separator CLI
    cli = shutil.which('audio-separator')
    if not cli:
        scripts_dir = os.path.join(os.path.dirname(sys.executable), 'Scripts') if sys.executable else ''
        cand = os.path.join(scripts_dir, 'audio-separator.exe') if scripts_dir else ''
        if cand and os.path.isfile(cand):
            cli = cand
    if cli:
        model_dir, model_fn = _resolve_ai_model('', '')
        if os.path.isfile(os.path.join(model_dir, model_fn)):
            return {'kind': 'cli', 'cli': cli, 'device': ('cuda' if _has_cuda_k() else 'cpu'),
                    'model_dir': model_dir, 'model_fn': model_fn, 'mode': 'cli'}

    raise RuntimeError('AI 人声分离尚未安装或未就绪（%s），可在「✨ AI引擎」安装；K 歌已自动回退原版伴奏/本地消音'
                       % (rt_err or '未检测到可用分离环境'))


def _ai_locate_backend():
    """兼容旧调用：返回 (sep_python_or_cli, is_cli, model_dir, model_filename)。未安装时抛异常。"""
    plan = _ai_sep_plan()
    model_dir, model_fn = plan['model_dir'], plan['model_fn']
    if plan['kind'] == 'cli':
        return plan['cli'], True, model_dir, model_fn
    return plan['python'], False, model_dir, model_fn


def strip_vocals_ai(item):
    """AI 人声分离生成 K 歌伴奏：优先走 ai_packs.get_sep_runtime() 统一 runner，兼容本机 sep_env。
    未安装、硬件不支持或执行失败时快速返回 ok=False，由 prepare 回退 B 站伴奏/本地消音。"""
    import queue
    try:
        key = item.get('key') or item.get('bvid') or ''
        if not re.match(r'^BV[0-9A-Za-z]{10}$', key or ''):
            return {'ok': False, 'error': '不支持的曲目'}
        out = ai_inst_path(key)
        if os.path.exists(out) and os.path.getsize(out) > 20000:
            _ai_set_prog(key, state='done', pct=100, stage='已有 AI 分离缓存', cached=True, finished=time.time())
            return {'ok': True, 'url': '/api/karaoke/aiaudio/%s' % key, 'cached': True, 'size': os.path.getsize(out)}

        _pr = _try_pro_strip(item)
        if _pr.get('ok'):
            return _pr

        try:
            plan = _ai_sep_plan()
        except Exception as e:
            msg = str(e)[:160] or 'AI 人声分离尚未安装'
            _ai_set_prog(key, state='error', pct=0, stage='AI 分离未就绪', error=msg)
            return {'ok': False, 'error': msg}

        model_dir = plan['model_dir']
        model_fn = plan['model_fn']
        if not os.path.isfile(os.path.join(model_dir, model_fn)):
            return {'ok': False, 'error': 'AI 分离模型文件缺失（%s），请到「✨ AI引擎」重新安装' % model_fn}

        ff = find_ffmpeg()
        if not ff:
            return {'ok': False, 'error': '缺少 ffmpeg'}
        lk = _key_lock(key)
        if not lk.acquire(timeout=30):
            _ai_set_prog(key, state='running', pct=max(1, int(_AI_PROG.get(key, {}).get('pct') or 5)), stage='该曲目正在后台分离中，请稍候')
            return {'ok': False, 'error': '该曲目正在进行 AI 分离，请稍候片刻再试'}

        t_all = time.time()
        work = os.path.join(KDIR, '_ai_work_' + _safe_key(key))
        os.makedirs(work, exist_ok=True)
        in_wav = os.path.join(work, 'src.wav')
        tmp = out + '.part.m4a'
        is_mdx = model_fn.lower().endswith('.onnx')
        short_model = 'MDX-Net' if is_mdx else 'BS-RoFormer'
        has_cuda_now = _has_cuda_k()
        try:
            sep_timeout = int(os.environ.get('BM_KARAOKE_AI_TIMEOUT') or (300 if is_mdx else 420))
        except Exception:
            sep_timeout = 300 if is_mdx else 420
        if not has_cuda_now:
            # 纯 CPU 机器收紧超时：避免大模型在 CPU 上长时间占满 CPU，失败后立即回退 bili/local 保底播放
            sep_timeout = min(sep_timeout, 300 if is_mdx else 240)
        if plan['kind'] == 'runner':
            cmd = [plan['python'], plan['runner_script'], model_dir, work, in_wav, model_fn]
            rt_dev = str(plan.get('device') or '').lower()
            using_gpu = (rt_dev == 'cuda') if rt_dev else has_cuda_now
        elif plan['kind'] == 'cli':
            cmd = [plan['cli'], in_wav, '-m', model_fn, '--model_file_dir', model_dir,
                   '--output_dir', work, '--output_format', 'WAV', '--use_soundfile', '--log_level', 'info']
            using_gpu = has_cuda_now
        else:
            cmd = [plan['python'], '-X', 'utf8', '-u', '-c', _SEP_RUNNER_CODE, model_dir, work, in_wav, model_fn]
            using_gpu = has_cuda_now

        dev_label = 'GPU' if using_gpu else 'CPU'
        try:
            import moni_log as _ml_strip_ai
            _ml_strip_ai.record_task_start('strip', 'AI消音生成伴奏', key=key,
                                           title=item.get('title') or key, gpu=bool(using_gpu),
                                           detail='AI 人声分离开始；key=%s；模型=%s；设备=%s' % (key, model_fn, dev_label))
        except Exception:
            pass
        _ai_set_prog(key, state='running', pct=2, stage='AI 准备：获取音频流…', started=t_all, model=model_fn, cached=False)

        try:
            src_local = item.get('local_audio') or item.get('audio_path') or ''
            if src_local and os.path.isfile(src_local):
                src_url = src_local
                is_local_file = True
            else:
                ent = app.fetch_playurl(item)
                urls = (ent or {}).get('urls') or []
                src_url = urls[0] if urls else ''
                is_local_file = False
            if not src_url:
                raise RuntimeError('拿不到音频流地址')

            _ai_set_prog(key, stage='AI 准备：解码原始音频为 WAV…', pct=5)
            ff_cmd = [ff, '-y', '-nostdin', '-v', 'error']
            if not is_local_file:
                ff_cmd += ['-user_agent', getattr(app, 'UA', 'Mozilla/5.0'),
                           '-headers', 'Referer: https://www.bilibili.com/\r\n']
            ff_cmd += ['-i', src_url, '-vn', '-ar', '44100', '-ac', '2', in_wav]
            subprocess.run(ff_cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=180, creationflags=NO_WIN, check=True)
            if not os.path.isfile(in_wav) or os.path.getsize(in_wav) < 10000:
                raise RuntimeError('解码后的音频文件为空')

            # 子进程环境：剥离主进程 PYTHONPATH，避免 3.13 runtime_pkgs 污染 sep_env 3.11 依赖；ffmpeg 目录加入 PATH
            env = dict(os.environ)
            for k in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP'):
                env.pop(k, None)
            env['PYTHONIOENCODING'] = 'utf-8'
            env['PYTHONUTF8'] = '1'
            env['PATH'] = os.path.dirname(ff) + os.pathsep + env.get('PATH', '')
            env.pop('AUDIO_SEPARATOR_MODEL_DIR', None)  # 避免外部变量覆盖传入的 model_file_dir
            if not has_cuda_now:
                env['CUDA_VISIBLE_DEVICES'] = '-1'
            if plan['kind'] == 'runner':
                env['BM_SEP_PYTHONPATH'] = ';'.join(str(x) for x in (plan.get('pythonpath') or []) if x)
                env['BM_SEP_DEVICE'] = str(plan.get('device') or ('cuda' if using_gpu else 'cpu'))

            _ai_set_prog(key, pct=10,
                         stage='AI 分离：启动引擎并加载 %s 模型（%s）…' % (short_model, dev_label),
                         device=dev_label)
            t_sep0 = time.time()
            p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 env=env, cwd=work, creationflags=NO_WIN)
            q = queue.Queue()

            def _reader():
                try:
                    while True:
                        b = p.stdout.read(4096)
                        if not b:
                            break
                        q.put(b)
                except Exception:
                    pass
                finally:
                    q.put(None)

            threading.Thread(target=_reader, daemon=True).start()
            tail_buf = ''
            eof = False
            pct_now = 10
            if using_gpu:
                expected_sec = 18.0 if is_mdx else 38.0
            else:
                expected_sec = 90.0 if is_mdx else 150.0

            while True:
                try:
                    chunk = q.get(timeout=0.5)
                    if chunk is None:
                        eof = True
                    else:
                        tail_buf = (tail_buf + chunk.decode('utf-8', 'replace'))[-6000:]
                except queue.Empty:
                    pass

                if p.poll() is not None and eof:
                    break
                dt = time.time() - t_sep0
                if dt > sep_timeout:
                    try:
                        p.kill()
                        p.wait(timeout=5)
                    except Exception:
                        pass
                    if not has_cuda_now:
                        raise RuntimeError('AI 分离超时（纯 CPU 模式 >%d 秒），已自动切换保底伴奏音源' % sep_timeout)
                    raise RuntimeError('AI 分离超时（>%d 秒），建议切换到「性价比极速包」' % sep_timeout)

                found_pct = None
                for m in re.finditer(r'(\d{1,3})%\|', tail_buf):
                    v = int(m.group(1))
                    if 0 <= v <= 100:
                        found_pct = v
                frac = min(0.95, 1.0 - math.exp(-dt / (expected_sec * 0.62)))
                time_pct = 18.0 + frac * 77.0
                if found_pct is not None:
                    est_pct = max(22.0 + found_pct * 0.70, time_pct)
                    st_txt = 'AI 分离：%s 推理中（%s · %d%% · 已进行 %ds）' % (short_model, dev_label, found_pct, int(dt))
                else:
                    est_pct = time_pct
                    st_txt = 'AI 分离：%s 正在分离人声与伴奏（%s · 已进行 %ds）' % (short_model, dev_label, int(dt))
                if est_pct > pct_now:
                    pct_now = min(95.0, est_pct)
                _ai_set_prog(key, pct=round(pct_now, 1), stage=st_txt, device=dev_label)

            rc = p.returncode
            if rc != 0:
                lines = [ln.strip() for ln in tail_buf.strip().splitlines() if ln.strip()]
                tail_msg = ' / '.join(lines[-4:])[:200]
                raise RuntimeError('%s 分离进程退出码 %s：%s' % (short_model, rc, tail_msg))

            _ai_set_prog(key, pct=96, stage='AI 分离完成，正在编码伴奏（AAC 256k）…')
            cand_files = []
            for f in os.listdir(work):
                lf = f.lower()
                full = os.path.join(work, f)
                if os.path.normcase(full) == os.path.normcase(in_wav):
                    continue
                if not lf.endswith(('.wav', '.flac')) or not os.path.isfile(full):
                    continue
                cand_files.append((f, full))
            inst_stems = [(f, pth) for f, pth in cand_files if 'instrument' in f.lower() or 'no_vocals' in f.lower()]
            if not inst_stems:
                inst_stems = [(f, pth) for f, pth in cand_files if 'vocal' not in f.lower()]
            if not inst_stems:
                raise RuntimeError('AI 分离未找到伴奏输出文件')
            inst_stems.sort(key=lambda x: os.path.getsize(x[1]), reverse=True)
            stem = inst_stems[0][1]
            if not os.path.isfile(stem) or os.path.getsize(stem) < 10000:
                raise RuntimeError('AI 分离伴奏文件为空')

            r_enc = subprocess.run([ff, '-y', '-nostdin', '-v', 'error', '-i', stem,
                                    '-c:a', 'aac', '-b:a', '256k', '-movflags', '+faststart', tmp],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   timeout=120, creationflags=NO_WIN)
            if r_enc.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) < 20000:
                raise RuntimeError('伴奏编码 AAC 失败：' + (r_enc.stderr or b'').decode('utf-8', 'replace')[-120:])
            os.replace(tmp, out)
            took = round(time.time() - t_all, 1)
            _ai_set_prog(key, state='done', pct=100, stage='AI 人声分离完成（%s · %s）' % (short_model, dev_label), took=took)
            app.log('AI vocal strip done: %s model=%s %.1fs %d bytes' % (key, model_fn, time.time() - t_all, os.path.getsize(out)))
            try:
                import moni_log as _ml
                _ml.log_event('strip', 'AI消音生成伴奏',
                              detail='「%s」AI 人声分离完成（模型 %s · %s），伴奏已保存本地，耗时 %.1fs' % (
                                  item.get('title') or key, model_fn, dev_label, took),
                              duration_ms=float(took or 0) * 1000.0, files=[out], status='ok')
                _ml.record_artifact('strip', key, item.get('title') or key, [out],
                                    extra={'source': 'ai', 'label': 'AI消音伴奏（%s）' % model_fn,
                                           'model': model_fn, 'device': dev_label,
                                           'url': '/api/karaoke/aiaudio/%s' % key})
            except Exception:
                pass
            return {'ok': True, 'url': '/api/karaoke/aiaudio/%s' % key, 'cached': False,
                    'size': os.path.getsize(out), 'took': took, 'engine': 'ai', 'model': model_fn, 'device': dev_label}
        except Exception as e:
            msg = str(e) or repr(e)
            _ai_set_prog(key, state='error', pct=0, stage='AI 分离失败', error=msg[:200])
            try:
                app.log('strip_vocals_ai failed:', key, msg[:200])
            except Exception:
                pass
            return {'ok': False, 'error': 'AI 分离失败：' + msg[:140]}
        finally:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            try:
                shutil.rmtree(work, ignore_errors=True)
            except Exception:
                pass
            lk.release()
    except Exception as outer_e:
        return {'ok': False, 'error': 'AI 分离不可用：%s' % str(outer_e)[:120]}


def serve_ai_audio(handler, key, head_only=False):
    path = ai_inst_path(key)
    _serve_file(handler, path, head_only)


def serve_audio(handler, key, head_only=False):
    path = inst_path(key)
    _serve_file(handler, path, head_only)


def _serve_file(handler, path, head_only=False):
    if not os.path.exists(path):
        app.send_json(handler, 404, {'error': '还没有生成这首的伴奏，请先点「去人声」'})
        return
    size = os.path.getsize(path)
    start, end = 0, size - 1
    status = 200
    rng = handler.headers.get('Range')
    if rng:
        m = re.match(r'bytes=(\d*)-(\d*)', rng.strip())
        if m:
            a, b = m.group(1), m.group(2)
            if a == '' and b != '':
                n = int(b)
                start = max(0, size - n)
            else:
                start = int(a) if a else 0
                if b:
                    end = min(size - 1, int(b))
            if start >= size or start > end:
                try:
                    handler.send_response(416)
                    handler.send_header('Content-Range', 'bytes */%d' % size)
                    handler.send_header('Content-Length', '0')
                    handler.end_headers()
                except Exception:
                    pass
                return
            status = 206
    length = end - start + 1
    try:
        handler.send_response(status)
        handler.send_header('Content-Type', 'audio/mp4')
        handler.send_header('Accept-Ranges', 'bytes')
        handler.send_header('Content-Length', str(length))
        if status == 206:
            handler.send_header('Content-Range', 'bytes %d-%d/%d' % (start, end, size))
        handler.send_header('Cache-Control', 'no-store')
        handler.end_headers()
        if head_only:
            return
        with open(path, 'rb') as f:
            f.seek(start)
            remain = length
            while remain > 0:
                chunk = f.read(min(64 * 1024, remain))
                if not chunk:
                    break
                handler.wfile.write(chunk)
                remain -= len(chunk)
    except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
        pass


def info():
    return {'ffmpeg': find_ffmpeg(), 'dir': KDIR, 'cached': len(os.listdir(KDIR)) if os.path.isdir(KDIR) else 0}
