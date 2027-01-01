#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本机语音识别字幕 worker（用 Python 3.11 + faster-whisper 运行，服务进程不需要装这些依赖）。

用法: python asr_worker.py <BV号> [输出.json]
流程: 取 B 站该曲目的音频流 → 下载临时 m4a → 解码 → faster-whisper(small, int8, CPU) 识别
      → 长音频（>=3 分钟）按「每 20 句有效句一窗」分窗识别：达到 20 句即截断当前窗口，
        从当前窗口后半段起点继续识别（50% 重叠保留上下文、重叠区按时间去重），累计到第 40/60… 句直到结尾；
        短音频保持整段一次识别不变
      → 覆盖率校验（以真实有声结尾为基准）→ 若识别提前停止，自动把没覆盖到的尾部再识别补齐
      → 写成 {"ok": true, "lines": [[t0, "歌词行", t1], ...], "lang": "zh", "took": 12.3,
               "dur": 147.1, "speech_end": 139.5, "coverage": 0.98, "passes": 1}
"""
import os
import re
import sys
import json
import time

try:
    import paths as _paths
    HERE = _paths.resource_root()
except Exception:
    HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def setup_runtime_paths():
    """按当前解释器 ABI(cp311/cp313)挑选匹配的 faster-whisper / ctranslate2 / av 包目录。
    修复 _asrpkgs(仅 cp311 二进制) 盖过 3.13 runtime_pkgs 导致 ctranslate2._ext 导入失败、报无 StorageView 的问题。"""
    tag = 'cp%d%d' % sys.version_info[:2]
    cand_env = (os.environ.get('BM_ASR_PKGS_DIR') or '').strip()
    pkgs = cand_env if (cand_env and os.path.isdir(cand_env)) else os.path.join(HERE, 'runtime_pkgs')
    alt_pkgs = os.path.join(HERE, 'runtime_pkgs')
    asrpk = os.path.join(HERE, '_asrpkgs')

    def _has_ct(d):
        cdir = os.path.join(d, 'ctranslate2')
        try:
            names = os.listdir(cdir)
        except OSError:
            return False
        return any(fn.startswith('_ext.') and tag in fn and fn.endswith('.pyd') for fn in names)

    cands = []
    for d in (pkgs, alt_pkgs):
        if os.path.isdir(d) and d not in cands:
            cands.append(d)
    front = []
    for d in cands:
        if _has_ct(d) and os.path.isdir(os.path.join(d, 'faster_whisper')):
            front.append(d)
            break
    if not front and os.path.isdir(asrpk) and _has_ct(asrpk):
        front.append(asrpk)
    while asrpk in sys.path:
        sys.path.remove(asrpk)
    for d in reversed(front):
        while d in sys.path:
            sys.path.remove(d)
        sys.path.insert(0, d)
    if not front and os.path.isdir(asrpk) and _has_ct(asrpk):
        sys.path.insert(0, asrpk)
    if not front:
        for d in reversed(cands):
            while d in sys.path:
                sys.path.remove(d)
            sys.path.append(d)
    for d in front:
        for sub in ('', 'ctranslate2', 'av'):
            p = os.path.join(d, sub) if sub else d
            if os.path.isdir(p):
                try:
                    os.add_dll_directory(p)
                except Exception:
                    pass


setup_runtime_paths()

import paths
LOG = os.path.join(paths.dir('asr'), 'asr.log')
SR = 16000
TAIL_GAP = 12.0        # 有声结尾之后还差超过这么多秒没有字幕 → 认为识别提前停止，自动补识别
MAX_TAIL_PASSES = 3    # 尾部最多补识别几次
RMS_THR = 0.010        # 0.5s 窗 RMS 低于该值视为静音（约 -40 dBFS）
WINDOW_MIN_SEC = 180.0 # 音频短于该值（3 分钟）沿用原「整段一次识别」路径，保持向后兼容
WINDOW_MAX_SEC = 240.0 # 单窗最长音频秒数：限制单次喂给模型的上下文长度，避免长视频整段识别质量劣化
WINDOW_SEGS = 20       # 分窗阈值：窗口内有效句数达到 20 句即截断，从当前窗口后半段继续识别
WINDOW_MIN_ADVANCE = 2.0  # 下一窗起点至少前进的秒数，防止极短句窗口原地打转


def log(*a):
    try:
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(time.strftime('[%m-%d %H:%M:%S] ') + ' '.join(str(x) for x in a) + '\n')
    except Exception:
        pass


def _download(key, dst):
    import app
    try:
        if not (getattr(app, 'STATE', {}).get('items')):
            app.load_library()
    except Exception:
        pass
    item = app.find_item(key) or app.item_from_bvid(key)
    if not item:
        raise RuntimeError('曲目不存在: %s' % key)
    ent = app.fetch_playurl(item)
    urls = (ent or {}).get('urls') or []
    if not urls:
        raise RuntimeError('拿不到音频流地址')
    last = ''
    import urllib.request
    for u in urls[:3]:
        try:
            req = urllib.request.Request(u, headers={
                'User-Agent': app.UA,
                'Referer': 'https://www.bilibili.com/',
                'Origin': 'https://www.bilibili.com',
            })
            with urllib.request.urlopen(req, timeout=30) as r, open(dst, 'wb') as f:
                while True:
                    b = r.read(256 * 1024)
                    if not b:
                        break
                    f.write(b)
            if os.path.exists(dst) and os.path.getsize(dst) > 10000:
                return dst
        except Exception as e:
            last = repr(e)[:120]
    raise RuntimeError('音频下载失败 ' + last)


_BAD_ONLY_RE = re.compile(
    r'^(music|♪+|\[?音乐\]?|\[?music\]?|谢谢观看|感谢观看|谢谢收看|请不吝点赞.*|订阅.*转发.*|'
    r'字幕由.*提供|本字幕由.*|amara\.org|字幕志愿者.*|youtube|明镜与点点栏目)$', re.I)

# 纯音乐/间奏里 Whisper 常见的幻觉句（多谢观看 / 求订阅之类），整句丢弃
_HALLUC_RE = re.compile(
    r'^(thank(s| you)?\s*(so much)?\s*for\s*(watching|viewing|listening|your\s*watching).*|'
    r'thank(s| you)?\s*for\s*watching.*|(please\s*)?(like|subscribe|comment).{0,20}(subscribe|channel).*|'
    r'please\s*subscribe.*|(don\'?t|do not)\s*forget\s*to\s*(like|subscribe).*|'
    r'(.*请不吝点赞.*|.*点赞.*订阅.*转发.*|.*订阅.*转发.*打赏.*)|'
    r'(.*谢谢(大家|各位|您的|你的)?(观看|收看|收看本视频).*)|'
    r'(.*感谢(大家|各位|您的|你的)?(观看|收看|支持).{0,12})|'
    r'(.*字幕(由|制作|提供|志愿者).*)|(.*明镜与点点.*)|(.*(赞助|打赏).{0,6}频道.*))$', re.I)


def _collapse_loops(t):
    """折叠字符串内部的循环复读（如 'brr brr brr ...' 上百次或中文短语连刷）"""
    if not t:
        return ''
    t = re.sub(r'(.)\1{5,}', r'\1\1\1', t)
    t = re.sub(r'([A-Za-z]{1,4})\1{6,}', lambda m: m.group(1) * 2, t)
    t = re.sub(r'([\u4e00-\u9fff]{1,4})\1{4,}', lambda m: m.group(1) * 2, t)
    toks = t.split(' ')
    if len(toks) >= 6:
        out = []
        i, n = 0, len(toks)
        while i < n:
            best_p, best_run = 0, 1
            for p in range(1, 9):
                if i + p * 4 > n:
                    break
                blk = ' '.join(toks[i:i + p]).lower()
                run, j = 1, i + p
                while j + p <= n and ' '.join(toks[j:j + p]).lower() == blk:
                    run += 1
                    j += p
                if run >= 4 and run > best_run:
                    best_p, best_run = p, run
            if best_p:
                out.extend(toks[i:i + best_p])
                if best_p >= 2:
                    out.extend(toks[i:i + best_p])
                i += best_p * best_run
            else:
                out.append(toks[i])
                i += 1
        t = ' '.join(out)
    return t.strip()


def _chunk_long(s, limit=24):
    s = s.strip()
    if len(s) <= limit:
        return [s] if s else []
    toks = s.split(' ')
    chunks = []
    if len(toks) > 2:
        cur = ''
        for w in toks:
            if cur and len(cur) + 1 + len(w) > limit:
                chunks.append(cur)
                cur = w
            else:
                cur = (cur + ' ' + w).strip()
            while len(cur) > limit:
                chunks.append(cur[:limit])
                cur = cur[limit:]
        if cur:
            chunks.append(cur)
    else:
        for i in range(0, len(s), limit):
            chunks.append(s[i:i + limit])
    return [c for c in chunks if c]


def _clean(txt):
    t = re.sub(r'\s+', ' ', (txt or '')).strip()
    t = t.strip('♪').strip()
    return _collapse_loops(t)


def _split_time(t0, t1, text):
    """按标点把一段切成多行歌词，超长段再按字数/词切短，按字数比例分配时间"""
    raw_parts = [p.strip() for p in re.split(r'[，。！？,.!?；;、\n]+', text) if p.strip()]
    parts = []
    for p in raw_parts:
        parts.extend(_chunk_long(p, 24))
    if len(parts) <= 1:
        return [[round(t0, 2), parts[0] if parts else text, round(t1, 2)]]
    total = sum(len(p) for p in parts) or 1
    span = max(0.3, t1 - t0)
    cur = t0
    out = []
    for p in parts:
        d = span * len(p) / total
        out.append([round(cur, 2), p, round(cur + d, 2)])
        cur += d
    return out


_MODEL_CACHE = {}


def _asr_limits():
    """读取性能调配设置（bm_paths.json 的 perf 键），返回 (线程数, 最大识别秒数, 是否低优先级)"""
    try:
        cfg = paths.get_perf_cfg()
    except Exception:
        cfg = {}
    cores = max(2, (os.cpu_count() or 8) // 2)
    mode = cfg.get('asr_mode') or 'auto'
    if mode == 'fast':
        threads = max(4, min(12, cores // 2))
        low_prio = False
    elif mode == 'balanced':
        threads = min(max(4, min(8, cores // 4)), max(4, min(12, cores // 4)))
        low_prio = True
    else:
        threads = min(4, max(2, cores // 4))  # 默认智能省电：最多 4 线程，不再硬吃 8 线程
        low_prio = True
    try:
        threads = int(os.environ.get('BM_ASR_THREADS') or threads)
    except Exception:
        pass
    threads = max(1, min(cores, threads))
    try:
        max_min = float(cfg.get('asr_max_minutes') or 15)
    except Exception:
        max_min = 15.0
    max_min = max(1.0, min(120.0, max_min))
    return threads, max_min * 60.0, low_prio


def _set_low_priority(enable=True):
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.GetCurrentProcess()
        # 0x00004000 = BELOW_NORMAL_PRIORITY_CLASS（后台字幕绝不抢前台音频与画面渲染的 CPU）
        k32.SetPriorityClass(h, 0x00004000 if enable else 0x00000020)
    except Exception:
        pass


def _probe_duration_sec(ff, path):
    """用 ffmpeg 容器头快速读时长（约 0.1s），避免为探时长先解码整个 8 小时音频"""
    import subprocess
    try:
        r = subprocess.run([ff, '-hide_banner', '-i', path], capture_output=True, text=True, timeout=10)
        txt = (r.stderr or '') + (r.stdout or '')
        m = re.search(r'Duration:\s*(\d+):(\d+):([0-9.]+)', txt)
        if m:
            return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return 0.0


def _get_model(model_dir, WhisperModel, threads):
    """常驻识别进程里复用同一个模型实例，避免每次重新加载；切换档位模型时清理旧缓存防止内存膨胀"""
    key = (os.path.normcase(os.path.abspath(str(model_dir or ''))), int(threads))
    m = _MODEL_CACHE.get(key)
    if m is None:
        for old_k in list(_MODEL_CACHE.keys()):
            if old_k != key:
                old_m = _MODEL_CACHE.pop(old_k, None)
                try:
                    del old_m
                except Exception:
                    pass
        try:
            import gc
            gc.collect()
        except Exception:
            pass
        # 队列常驻 worker 独立运行（与 8766 的 GPU 槽位不共享互斥锁），固定 CPU int8 不跨进程抢显存；
        # 档位通过模型大小（small/medium/turbo）与线程数调节消耗。
        m = WhisperModel(model_dir, device='cpu', compute_type='int8', cpu_threads=int(threads))
        _MODEL_CACHE[key] = m
    return m


def _tier_cpu_asr_cfg():
    """从媒体梯度策略模块读取当前预算对应模型目录与线程数（失败回退 None，沿用旧默认）。"""
    try:
        import media_tier_policy as _mtp
        p = _mtp.resolve_asr_plan()
        if p.get('model_dir') and os.path.isfile(os.path.join(p['model_dir'], 'model.bin')):
            return {'model_dir': p['model_dir'], 'model_id': p.get('model_id') or '',
                    'threads': max(2, min(12, int(p.get('cpu_threads') or 4)))}
    except Exception:
        pass
    return None


def _speech_end(a):
    """最后一个有声位置（按 0.5s 窗 RMS 判断），末尾留 1.5s 余量；纯静音返回 0"""
    try:
        import numpy as np
        n = len(a)
        step = int(SR * 0.5)
        last = 0.0
        for i in range(0, n, step):
            seg = a[i:i + step]
            if not len(seg):
                break
            rms = float(np.sqrt((seg * seg).mean()))
            if rms > RMS_THR:
                last = (i + len(seg)) / float(SR)
        if last <= 0:
            return 0.0
        return min(n / float(SR), last + 1.5)
    except Exception:
        return 0.0


def _asr_req_cancelled():
    """检查父进程为当前 ASR 请求写入的 .cancel 标记（用于切歌/刷新时立即中止逐段推理）。"""
    try:
        ra = float(os.environ.get('BM_ASR_REQ_AT') or 0.0)
    except Exception:
        ra = 0.0
    if not ra:
        return False
    try:
        jd = paths.asr_jobs_dir()
    except Exception:
        return False
    # key 在 transcribe 内通过模块局部变量记录
    key = os.environ.get('BM_ASR_CUR_KEY') or ''
    if not key:
        return False
    cp = os.path.join(jd, re.sub(r'[^0-9A-Za-z_\-]', '_', key) + '.cancel')
    try:
        if not os.path.exists(cp):
            return False
        try:
            import json as _json_c
            with open(cp, 'r', encoding='utf-8') as f:
                cts = float((_json_c.load(f) or {}).get('ts') or os.path.getmtime(cp))
        except Exception:
            cts = os.path.getmtime(cp)
        return bool(cts > ra + 1e-3)
    except Exception:
        return False


def _run_pass(m, audio, eff_limit=0, skip_before=0.0, state=None, language=None):
    """跑一遍识别，返回全部原始片段 [{a,b,txt,lp,ns}] 与 info（支持取消标记立即中断 segment 迭代）。
    分窗模式（eff_limit > 0）：窗口内「有效句数」（_filter_segs 过滤后、且结束时间 > skip_before 的重叠区）
    达到 eff_limit 时立即停止生成器迭代并截断本窗；截断点（窗口内相对秒数）与是否命中写入 state。
    language 非空时强制该语种解码（分窗续识别沿用首窗语种，避免窗口重启后语种漂移成韩/日/英）。"""
    tkw = dict(
        beam_size=1, vad_filter=False, condition_on_previous_text=False,
        no_speech_threshold=None, temperature=[0.0, 0.2, 0.4],
    )
    if language:
        tkw['language'] = language
    segs, info = m.transcribe(audio, **tkw)
    out = []
    hit = False
    cutoff = 0.0
    eff_new = 0
    try:
        for s in segs:
            if _asr_req_cancelled():
                raise RuntimeError('BM_ASR_CANCELLED')
            txt = _clean(getattr(s, 'text', ''))
            a = max(0.0, float(getattr(s, 'start', 0) or 0))
            b = max(a + 0.3, float(getattr(s, 'end', 0) or (a + 1)))
            try:
                lp = float(getattr(s, 'avg_logprob', 0) or 0)
                ns = float(getattr(s, 'no_speech_prob', 0) or 0)
            except Exception:
                lp, ns = 0.0, 0.0
            out.append({'a': a, 'b': b, 'txt': txt, 'lp': lp, 'ns': ns})
            if eff_limit and len(out) >= eff_limit:
                kept_now = _filter_segs(out)
                cnt, last_b = 0, 0.0
                for k in kept_now:
                    if k['b'] > skip_before + 0.4:
                        cnt += 1
                        last_b = max(last_b, k['b'])
                eff_new = cnt
                if cnt >= eff_limit:
                    hit = True
                    cutoff = last_b
                    break
    finally:
        try:
            close = getattr(segs, 'close', None)
            if close:
                close()
        except Exception:
            pass
    if state is not None:
        if not hit:
            kept_all = _filter_segs(out)
            eff_new = sum(1 for k in kept_all if k['b'] > skip_before + 0.4)
            cutoff = max([x['b'] for x in out] or [0.0])
        state['hit_limit'] = hit
        state['eff_new'] = eff_new
        state['cutoff'] = cutoff
    return out, info


def _run_windowed(m, audio, key='', language=None):
    """长音频分窗识别（每 20 句一窗）：
    当前窗口从 win_start 开始识别（单窗最多 WINDOW_MAX_SEC 秒）；窗口内有效句数达到 WINDOW_SEGS（20 句）
    即截断本次识别，下一窗从「当前窗口后半段起点」继续（50% 重叠保留上下文），重叠区按时间去重；
    累计到第 40、60… 句继续往后推进直到音频结尾。返回全局时间、已过滤去重后的 kept 与统计信息。"""
    dur = len(audio) / float(SR)
    win_start = 0.0
    covered = 0.0          # 已合并片段的全局结束时间（重叠去重游标）
    kept = []
    raw_total = 0
    wins = 0
    lang = ''
    lang_p = 0.0
    preset_lang = str(language or '').strip()
    lock_lang = preset_lang   # 指定语种优先；否则首窗语种可信时锁定，避免重启后语种漂移
    while win_start < dur - 0.5:
        if _asr_req_cancelled():
            raise RuntimeError('BM_ASR_CANCELLED')
        win_end = min(dur, win_start + WINDOW_MAX_SEC)
        i0 = int(round(win_start * SR))
        i1 = int(round(win_end * SR))
        chunk = audio[i0:i1]
        if len(chunk) < int(SR * 0.3):
            break
        # 上一窗已覆盖到 covered，重叠区（<= covered）里的句子不计入本窗 20 句配额
        skip_before = max(0.0, covered - win_start)
        st = {}
        w_raw, info = _run_pass(m, chunk, eff_limit=WINDOW_SEGS, skip_before=skip_before, state=st,
                                language=lock_lang or None)
        wins += 1
        w_lang = getattr(info, 'language', '') or ''
        # W54：语种脚本兜底（whisper 常把中文歌误判成 ja/ko；若文本几乎全是汉字且无假名/谚文，纠正为 zh）
        try:
            _tx_all = ''.join(str(s.get('txt') or '') for s in w_raw)
            _han = sum(1 for ch in _tx_all if '\u4e00' <= ch <= '\u9fff')
            _kana = sum(1 for ch in _tx_all if '\u3040' <= ch <= '\u30ff')
            _hang = sum(1 for ch in _tx_all if '\uac00' <= ch <= '\ud7a3')
            if w_lang == 'ja' and _han >= 8 and _kana < max(2, int(_han * 0.12)):
                w_lang = 'zh'
            elif w_lang == 'ko' and _han >= 8 and _hang < max(2, int(_han * 0.12)):
                w_lang = 'zh'
        except Exception:
            pass
        if wins == 1:
            lang = w_lang
            try:
                lang_p = float(getattr(info, 'language_probability', 0) or 0)
            except Exception:
                lang_p = 0.0
        raw_total += len(w_raw)
        # 偏移回全局时间
        w_abs = []
        for s in w_raw:
            s2 = dict(s)
            s2['a'] = s['a'] + win_start
            s2['b'] = s['b'] + win_start
            w_abs.append(s2)
        prev_raw = [(s.get('txt') or '').lower() for s in kept[-4:]]
        w_kept = _filter_segs(w_abs, prev_raw=prev_raw)
        add = []
        for s in w_kept:
            if s['b'] <= covered + 0.4:
                continue                                # 完全落在重叠区（上一窗已识别过）
            if s['a'] < covered - 0.2:
                s = dict(s)
                s['a'] = max(s['a'], covered - 0.2)     # 跨重叠区的片段裁掉重复开头
            add.append(s)
        kept.extend(add)
        if add:
            covered = max(covered, max(s['b'] for s in add))
        # 首窗语种检测可信且确实识别出足够人声 → 后续窗口强制同语种（否则窗口重启可能把中文歌漂成韩文）
        # W54：首窗文本过短（片头/间奏）不锁；若锁定后某窗有效句为 0，则解锁让下一窗重新检测，避免错锁放大
        if wins == 1 and not preset_lang and w_lang and lang_p >= 0.5 and len(add) >= 3:
            _chars_lock = sum(len(str(s.get('txt') or '')) for s in add)
            if _chars_lock >= 8:
                lock_lang = w_lang
        elif lock_lang and not add and not preset_lang:
            lock_lang = ''
        hit = bool(st.get('hit_limit'))
        reached_end = win_end >= dur - 0.5
        if hit:
            cut = min(win_end, max(win_start, win_start + float(st.get('cutoff') or 0.0)))
        else:
            cut = win_end
        # 下一窗从当前窗口后半段（截断点与窗口起点的一半）继续
        nxt = win_start + (cut - win_start) / 2.0
        if nxt < win_start + WINDOW_MIN_ADVANCE:
            nxt = win_start + WINDOW_MIN_ADVANCE
        log('window#%d %s start=%.1f end=%.1f cut=%.1f hit=%s raw=%d add=%d kept=%d lang=%s lock=%s next=%.1f' % (
            wins, key, win_start, win_end, cut, hit, len(w_raw), len(add), len(kept), w_lang, lock_lang, nxt))
        if not hit and reached_end:
            break                                       # 已识别到音频末尾且未截断，结束
        win_start = nxt
    kept.sort(key=lambda s: (s['a'], s['b']))
    return {'kept': kept, 'raw_count': raw_total, 'lang': lang, 'lang_p': lang_p, 'windows': wins}


def _filter_segs(segs, prev_raw=None):
    """过滤空行 / 纯音乐幻觉 / 置信度极低 / 连续复读循环，返回新列表"""
    kept = []
    recent = list(prev_raw or [])[-2:]
    for s in segs:
        txt = s['txt']
        recent.append((txt or '').lower())
        if len(recent) > 4:
            recent.pop(0)
        if not txt:
            continue
        if _BAD_ONLY_RE.match(txt) or _HALLUC_RE.match(txt):
            continue
        ns, lp = s.get('ns', 0.0), s.get('lp', 0.0)
        # 置信度极低（且无语音概率高）才丢；不再用旧的 ns>0.8&lp<-0.8 —— 音乐很响的歌会被整段误杀
        if ns > 0.85 and lp < -1.5:
            continue
        # 单字/超短且无语音概率高的语气碎片（如结尾的 "I" / "you"）
        if len(txt) <= 2 and ns > 0.8:
            continue
        # 同一句连续出现 3 次以上（Whisper 卡死复读）
        low = txt.lower()
        if len(recent) >= 4 and recent[-2] == low and recent[-3] == low and recent[-4] == low:
            continue
        kept.append(s)
    return kept


def _setup_external_runtime():
    setup_runtime_paths()


def _decode_pcm_ffmpeg(src, ff, sr=16000):
    """用 ffmpeg 直接解码为 16kHz 单声道 float32 数组，避开 PyAV 新版删除 metadata_errors 参数的兼容问题。"""
    import subprocess
    import numpy as np
    if not ff or not os.path.isfile(ff):
        return None
    try:
        r = subprocess.run([ff, '-nostdin', '-v', 'error', '-i', src, '-vn', '-ac', '1', '-ar', str(sr),
                            '-f', 'f32le', '-acodec', 'pcm_f32le', 'pipe:1'],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if r.returncode != 0 or not r.stdout:
            log('ffmpeg pcm decode fail rc=%s err=%s' % (r.returncode, r.stderr[:200]))
            return None
        return np.frombuffer(r.stdout, dtype=np.float32).copy()
    except Exception as e:
        log('ffmpeg pcm decode exc %r' % (e,))
        return None


def transcribe(key, out_path, model_name='faster-whisper-small'):
    t_all = time.time()
    prev_ck = os.environ.get('BM_ASR_CUR_KEY')
    os.environ['BM_ASR_CUR_KEY'] = str(key or '')
    try:
        return _transcribe_impl(key, out_path, model_name=model_name, t_all=t_all)
    finally:
        if prev_ck is None:
            os.environ.pop('BM_ASR_CUR_KEY', None)
        else:
            os.environ['BM_ASR_CUR_KEY'] = prev_ck


def _transcribe_impl(key, out_path, model_name='faster-whisper-small', t_all=None):
    t_all = float(t_all or time.time())
    _setup_external_runtime()
    try:
        from faster_whisper import WhisperModel
        from faster_whisper.audio import decode_audio
    except Exception as e:
        raise RuntimeError('faster-whisper 不可用: %r' % (e,))
    model_dir = os.environ.get('BM_ASR_MODEL_DIR') or ''
    candidates = [
        model_dir,
        os.path.join(paths.dir('asr'), 'models', model_name),
        os.path.join(paths.SOURCE_DIR, 'asr_models', model_name),
        paths.resource_path(os.path.join('asr_models', model_name)),
    ]
    model_dir = next((d for d in candidates if d and os.path.isdir(d) and os.path.isfile(os.path.join(d, 'model.bin'))), '') or model_name
    tmp = os.path.join(paths.dir('asr'), 'asr_tmp_%s.m4a' % re.sub(r'[^0-9A-Za-z_\-]', '_', key))
    wrote = False
    try:
        _download(key, tmp)
        wrote = True
        threads, max_dur_sec, low_prio = _asr_limits()
        _set_low_priority(low_prio)
        t0 = time.time()
        # 先用 ffmpeg 容器头快速探时长：超长视频直接跳过，绝不先下载/解码几小时音频去跑模型
        try:
            import shutil
            ff = paths.resource_path('ffmpeg.exe')
            if not (ff and os.path.isfile(ff)):
                ff = os.path.join(os.path.dirname(os.path.abspath(paths.SOURCE_DIR)), 'tools', 'ffmpeg.exe')
            if not os.path.isfile(ff):
                ff = shutil.which('ffmpeg') or ''
            if ff:
                pdur = _probe_duration_sec(ff, tmp)
                if pdur > max_dur_sec:
                    log('worker skip too-long', key, 'dur=%.1f max=%.1f' % (pdur, max_dur_sec))
                    return {
                        'ok': False, 'source': 'asr', 'source_name': '本机识别字幕', 'lines': [],
                        'dur': round(pdur, 1), 'took': round(time.time() - t_all, 1),
                        'error': '视频时长 %.0f 分钟超过字幕自动识别上限 %.0f 分钟（超长合集/循环播放会导致后台长时间吃满 CPU，已自动跳过）。如确需识别可在「设置 → 硬件与性能调配」中调高上限。' % (pdur / 60.0, max_dur_sec / 60.0),
                    }
        except Exception:
            pass
        _tier_cfg = _tier_cpu_asr_cfg()
        _tier_model_id = ''
        if _tier_cfg:
            model_dir = _tier_cfg['model_dir']
            _tier_model_id = _tier_cfg.get('model_id') or ''
            threads = _tier_cfg['threads']
        m = _get_model(model_dir, WhisperModel, threads)
        audio = _decode_pcm_ffmpeg(tmp, ff, SR) if ff else None
        if audio is None or len(audio) == 0:
            try:
                audio = decode_audio(tmp, sampling_rate=SR)
            except Exception as e:
                raise RuntimeError('音频解码失败: %r' % (e,))
        dur = len(audio) / float(SR) if len(audio) else 0.0
        if dur < 1.0:
            raise RuntimeError('音频过短或解码为空')
        send = _speech_end(audio)
        if send <= 0:
            send = dur
        max_dur_sec = _asr_limits()[1]
        if dur > max_dur_sec:
            return {
                'ok': False, 'source': 'asr', 'source_name': '本机识别字幕', 'lines': [],
                'dur': round(dur, 1), 'took': round(time.time() - t_all, 1),
                'error': '视频时长 %.0f 分钟超过字幕自动识别上限 %.0f 分钟（超长合集/循环播放会导致后台长时间吃满 CPU，已自动跳过）。如确需识别可在「设置 → 硬件与性能调配」中调高上限。' % (dur / 60.0, max_dur_sec / 60.0),
            }
        log('worker start', key, 'bytes=%d dur=%.1f speech_end=%.1f' % (os.path.getsize(tmp), dur, send))
        if _asr_req_cancelled():
            return {'ok': False, 'cancelled': True, 'source': 'asr', 'lines': [], 'error': '已取消'}
        # ---- 第 1 遍：短音频整曲一次识别；长音频（>=3 分钟）按 20 句分窗、后半段重叠续识别 ----
        win_info = None
        if dur >= WINDOW_MIN_SEC:
            try:
                win_info = _run_windowed(m, audio, key)
            except RuntimeError as _e_can:
                if str(_e_can) == 'BM_ASR_CANCELLED' or _asr_req_cancelled():
                    return {'ok': False, 'cancelled': True, 'source': 'asr', 'lines': [], 'error': '已取消'}
                raise
            lang = win_info.get('lang') or ''
            kept = win_info['kept']
            raw_n = int(win_info.get('raw_count') or 0)
            passes = max(1, int(win_info.get('windows') or 1))
            log('pass1 windowed windows=%d raw=%d kept=%d lang=%s dur=%.1f took=%.1f' % (
                passes, raw_n, len(kept), lang, dur, time.time() - t0))
        else:
            try:
                raw_all, info = _run_pass(m, audio)
            except RuntimeError as _e_can:
                if str(_e_can) == 'BM_ASR_CANCELLED' or _asr_req_cancelled():
                    return {'ok': False, 'cancelled': True, 'source': 'asr', 'lines': [], 'error': '已取消'}
                raise
            lang = getattr(info, 'language', '') or ''
            kept = _filter_segs(raw_all)
            raw_n = len(raw_all)
            passes = 1
            log('pass1 lang=%s p=%.2f raw=%d kept=%d dur=%.1f took=%.1f' % (
                lang, float(getattr(info, 'language_probability', 0) or 0), len(raw_all), len(kept),
                dur, time.time() - t0))
        # ---- 覆盖率校验 + 尾部补识别：绝不“识别到一半就停”，但每次最多切 120s、总预算最多 90s 防失控 ----
        cursor = max([s['b'] for s in kept] or [0.0])
        tail_note = ''
        tail_budget_start = time.time()
        for _ in range(MAX_TAIL_PASSES):
            if _asr_req_cancelled():
                return {'ok': False, 'cancelled': True, 'source': 'asr', 'lines': [], 'error': '已取消'}
            if time.time() - tail_budget_start > 90.0:
                tail_note += ' 尾部补识别已达 90 秒时限，已自动停止防止后台持续占用 CPU。'
                break
            gap = send - cursor
            if gap <= TAIL_GAP:
                break
            start = max(0.0, cursor - 3.0)
            # 修复：原先 end = send + 0.5 会把剩余几小时音频整块交给模型，导致单次补识别跑一小时以上
            end = min(dur, start + 120.0, send + 0.5)
            if end - start < 1.0:
                break
            chunk = audio[int(start * SR):int(end * SR)]
            try:
                c_raw, _ci = _run_pass(m, chunk)
            except Exception as e:
                log('tail pass failed', key, repr(e)[:120])
                tail_note += ' 尾部补识别出错：%s' % (str(e)[:60],)
                break
            # 偏移到全局时间，只保留覆盖到旧游标之后的片段，并丢掉与上一段重复的部分
            prev_raw = [(s['txt'] or '').lower() for s in kept[-4:]]
            c_abs = []
            for s in c_raw:
                s2 = dict(s)
                s2['a'] = s['a'] + start
                s2['b'] = s['b'] + start
                c_abs.append(s2)
            c_kept = _filter_segs(c_abs, prev_raw=prev_raw)
            add = []
            for s in c_kept:
                if s['b'] <= cursor + 0.4:
                    continue          # 完全落在已覆盖区间（重叠区）里
                if s['a'] < cursor - 0.2:
                    s = dict(s)
                    s['a'] = max(s['a'], cursor - 0.2)   # 跨重叠区的片段裁掉重复开头
                add.append(s)
            passes += 1
            new_end = max([s['b'] for s in add] or [0.0])
            log('tail pass start=%.1f end=%.1f raw=%d add=%d new_end=%.1f' % (start, end, len(c_raw), len(add), new_end))
            if not add or new_end <= cursor + 1.0:
                if not tail_note:
                    tail_note = ' 尾部 %.0f 秒未识别出人声（可能是纯音乐/伴奏）' % (gap,)
                break
            kept.extend(add)
            cursor = new_end
        kept.sort(key=lambda s: (s['a'], s['b']))
        # ---- 拼成歌词行（按标点拆行 + 时间单调）----
        lines = []
        for s in kept:
            seg_lines = _split_time(s['a'], s['b'], s['txt'])
            for ln in seg_lines:
                if lines:
                    prev_end = lines[-1][2]
                    if ln[0] < prev_end - 0.05:
                        ln[0] = round(prev_end, 2)
                    if ln[2] <= ln[0]:
                        ln[2] = round(ln[0] + 0.3, 2)
                lines.append(ln)
        chars = sum(len(x[1]) for x in lines)
        last_end = max([x[2] for x in lines] or [0.0])
        coverage = round(min(1.0, last_end / send), 3) if send > 0 else 1.0
        out = {
            'ok': bool(lines) and chars >= 4 and (coverage >= 0.45 or send < 15),
            'source': 'asr',
            'source_name': '本机识别字幕',
            'match': 'faster-whisper %s' % model_name.replace('faster-whisper-', ''),
            'lang': lang,
            'lines': lines,
            'raw_segments': raw_n,
            'passes': passes,
            'dur': round(dur, 1),
            'speech_end': round(send, 1),
            'coverage': coverage,
            'took': round(time.time() - t_all, 1),
        }
        if win_info is not None:
            out['windowed'] = True
            out['windows'] = int(win_info.get('windows') or 0)
            out['window_segs'] = WINDOW_SEGS
        if tail_note.strip():
            out['tail_note'] = tail_note.strip()
        if not out['ok']:
            if lines and coverage < 0.45:
                out['error'] = '本机识别只覆盖了前 %.0f%%，后半段没识别出清晰歌词（可能是纯音乐/伴奏）' % (coverage * 100)
            else:
                out['error'] = '本机识别没有识别出清晰的歌词（可能是纯音乐/伴奏或人声太轻）'
        log('worker done', key, 'ok=%s lines=%d cov=%.2f passes=%d took=%.1f' % (
            out['ok'], len(lines), coverage, passes, time.time() - t_all))
        return out
    finally:
        if wrote:
            try:
                os.remove(tmp)
            except Exception:
                pass


def main():
    if len(sys.argv) < 2:
        print('usage: asr_worker.py <key> [out.json]')
        return 2
    key = sys.argv[1]
    out_path = sys.argv[2] if len(sys.argv) > 2 else os.path.join(paths.dir('lyrics'), '%s.asr.json' % key)
    res = None
    try:
        res = transcribe(key, out_path)
    except Exception as e:
        log('worker failed:', key, repr(e)[:200])
        res = {'ok': False, 'source': 'asr', 'error': str(e)[:160]}
    try:
        tmp = out_path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(res, f, ensure_ascii=False)
        os.replace(tmp, out_path)
    except Exception as e:
        log('worker write failed:', repr(e)[:120])
        return 1
    log('worker done', key, 'ok=%s lines=%d took=%s' % (res.get('ok'), len(res.get('lines') or []), res.get('took')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
