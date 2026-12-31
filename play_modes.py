# -*- coding: utf-8 -*-
"""屏保精选歌单 & 免字幕 K 歌歌单自动生成器 + 按需字幕性能预算调度。

运行模式（持久化到 paths.root_dir()/play_mode_state.json）：
  normal           自由听歌：后台字幕 GPU 预生成/纠错全部暂停，只做轻量曲库匹配
  wallpaper        屏保模式：后台字幕 GPU 全部暂停，播炫酷纯歌曲视频
  karaoke_hardsub  免字幕 K 歌：用画面内嵌硬字幕 + 音视频错开时间轴，后台字幕 GPU 暂停
  ktv              火力全开 K 歌：后台提前为队列后几首生成精确字幕

注意：用户手动点「生成字幕」（/api/lyric/smart_gen）在任何模式下都不受后台暂停限制。
本模块的所有音频资产预产只拉音频流存 m4a，绝不下载视频本体，也绝不调用 GPU ASR/AI 消音。
"""
import io
import os
import re
import json
import math
import time
import sqlite3
import threading
import subprocess
import traceback
import urllib.parse

import paths
import music_detect

NO_WIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
MODES = ('normal', 'wallpaper', 'karaoke_hardsub', 'ktv')
DEFAULT_MODE = 'normal'
DEFAULT_OFFSET_SEC = 3.5

MODE_META = {
    'normal': {
        'label': '自由听歌',
        'desc': '普通听歌：只做轻量歌词匹配，后台字幕 GPU 识别与纠错全部暂停，把显卡留给听歌。',
    },
    'wallpaper': {
        'label': '屏保精选',
        'desc': '屏保歌单循环播放炫酷纯歌曲视频，不需要精确歌词，后台字幕 GPU 预生成全部暂停。',
    },
    'karaoke_hardsub': {
        'label': '免字幕 K歌（画面硬字幕）',
        'desc': '用视频内嵌歌词字幕与提前数秒的画面直接 K 歌（可切原版伴奏/消音伴奏），免生成字幕，后台预生成暂停。',
    },
    'ktv': {
        'label': 'K歌字幕火力全开',
        'desc': '后台按播放队列提前串行生成精确字幕并缓存，切下一首就有现成字幕。',
    },
}

_STATE_LOCK = threading.RLock()
_BUILD_LOCK = threading.RLock()
_MODE_CACHE = {'mode': None, 'mtime': -1.0, 'size': -1}
_STARTUP_SYNCED = [False]
_ORIG_META = {}          # key -> {'cid':..., 'page':..., 'aid':..., 'duration':...} 供内部取流用，避免重复请求 pagelist
_ORIG_META_LOCK = threading.RLock()

_BUILD_JOB = {
    'state': 'idle',
    'stage': '尚未开始一键精选（可点「一键精选生成」自动排歌并预存 K 歌音频）',
    'pct': 0,
    'cur_title': '',
    'done_items': 0,
    'total_items': 0,
    'message': '',
    'wall_count': 0,
    'kara_count': 0,
    'ready_count': 0,
    'started': 0.0,
}
_BUILD_THREAD = [None]
_JOB_COUNTS_SYNCED = [False]


# ---------------------------------------------------------------------------
# 路径与 JSON 原子读写
# ---------------------------------------------------------------------------
def _root():
    try:
        return paths.root_dir()
    except Exception:
        return os.path.dirname(os.path.abspath(__file__))


def _state_path():
    return os.path.join(_root(), 'play_mode_state.json')


def _curated_dir():
    return os.path.join(_root(), 'curated_playlists')


def _assets_dir():
    return os.path.join(_root(), 'karaoke_pm_assets')


def _wall_path():
    return os.path.join(_curated_dir(), 'wallpaper_playlist.json')


def _kara_path():
    return os.path.join(_curated_dir(), 'karaoke_playlist.json')


def _safe_key(key):
    return re.sub(r'[^0-9A-Za-z_.\-#]', '_', str(key or '')).replace('#', '_p')[:120] or 'unknown'


def _read_json(path, default=None):
    try:
        if os.path.isfile(path):
            with io.open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception:
        pass
    return default


def _write_json_atomic(path, obj):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + '.tmp.%d' % os.getpid()
    with io.open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write(json.dumps(obj, ensure_ascii=False, indent=2))
    os.replace(tmp, path)


def _canon_key(it):
    bv = str(it.get('bvid') or '').strip()
    k = str(it.get('key') or '').strip()
    try:
        pg = int(it.get('page') or 1)
    except Exception:
        pg = 1
    if pg > 1 and bv:
        # 与 app._page_item 的分 P key 规范一致（BV...#p2），保证播放器与取流拿到对应分 P
        return '%s#p%d' % (bv, pg)
    if k and k.startswith('BV') and ('#p' not in k or pg <= 1):
        return k.split('#')[0] if '#p' in k and pg <= 1 else k
    if k:
        return k
    return bv


def _remember_meta(it):
    try:
        k = _canon_key(it)
        bv = str(it.get('bvid') or '').strip()
        cid = it.get('cid')
        pg = int(it.get('page') or 1) if it.get('page') is not None else 1
        aid = it.get('aid') or it.get('avid') or 0
        dur = it.get('duration')
        with _ORIG_META_LOCK:
            for kk in {k, bv}:
                if not kk:
                    continue
                old = _ORIG_META.get(kk) or {}
                if cid and (pg <= 1 or kk == k):
                    old['cid'] = cid
                old.setdefault('page', pg)
                if pg > 1 and kk == k:
                    old['page'] = pg
                if aid:
                    old['aid'] = aid
                if dur:
                    old['duration'] = dur
                _ORIG_META[kk] = old
    except Exception:
        pass


def _play_item_for(it):
    """构造传给 app.fetch_playurl / fetch_video 的轻量 item，尽量带准 cid 避免额外网络请求。"""
    bv = str(it.get('bvid') or '').strip()
    k = _canon_key(it)
    pit = dict(it)
    pit['bvid'] = bv
    pit['key'] = bv
    with _ORIG_META_LOCK:
        m = dict(_ORIG_META.get(k) or _ORIG_META.get(bv) or {})
    cid = it.get('cid') or m.get('cid') or 0
    try:
        pg = int(it.get('page') or m.get('page') or 1)
    except Exception:
        pg = 1
    if cid:
        pit['cid'] = int(cid)
    elif pg > 1:
        # 无缓存 cid 的分 P 交给 app.resolve_cid 自动按 page 选 cid
        pit['page'] = pg
    if not pit.get('aid'):
        pit['aid'] = m.get('aid') or 0
    return pit


# ---------------------------------------------------------------------------
# 任务一：运行模式与字幕性能预算策略
# ---------------------------------------------------------------------------
def _sync_smart_auto_pregen(mode):
    """仅同步展示状态：切到 K歌模式不再擅自把后台字幕自动预生成改为开启（默认保持关闭，手动「生成字幕」不受限）。"""
    try:
        import smart_lyric
        cur = bool(smart_lyric.get_cfg().get('auto_pregen'))
        if cur:
            smart_lyric.set_cfg({'auto_pregen': False})
    except Exception:
        pass


def get_mode():
    p = _state_path()
    m = DEFAULT_MODE
    try:
        st = os.stat(p)
        with _STATE_LOCK:
            if (_MODE_CACHE['mtime'] != st.st_mtime or _MODE_CACHE['size'] != st.st_size
                    or _MODE_CACHE['mode'] not in MODES):
                d = _read_json(p, {}) or {}
                val = str(d.get('mode') or DEFAULT_MODE)
                _MODE_CACHE['mode'] = val if val in MODES else DEFAULT_MODE
                _MODE_CACHE['mtime'] = st.st_mtime
                _MODE_CACHE['size'] = st.st_size
            m = _MODE_CACHE['mode'] if _MODE_CACHE['mode'] in MODES else DEFAULT_MODE
    except Exception:
        m = DEFAULT_MODE
    with _STATE_LOCK:
        if not _STARTUP_SYNCED[0]:
            _STARTUP_SYNCED[0] = True
            # 进程首次读取模式时确保 smart_lyric.auto_pregen 与当前模式一致（默认 normal 即 False）
            _sync_smart_auto_pregen(m)
    return m


def set_mode(mode):
    mode = str(mode or '').strip()
    if mode not in MODES:
        raise ValueError('不支持的模式：%s（可选 normal / wallpaper / karaoke_hardsub / ktv）' % mode)
    with _STATE_LOCK:
        _write_json_atomic(_state_path(), {'mode': mode, 'updated_at': time.time()})
        try:
            st = os.stat(_state_path())
            _MODE_CACHE.update({'mode': mode, 'mtime': st.st_mtime, 'size': st.st_size})
        except Exception:
            _MODE_CACHE.update({'mode': mode, 'mtime': -1.0, 'size': -1})
        _STARTUP_SYNCED[0] = True
    _sync_smart_auto_pregen(mode)
    # 唤醒后台字幕预生成调度器：切到 ktv 立即开始备字幕；切出 ktv 下一轮 tick（<=3s）即暂停
    try:
        import pre_gen as _pg
        _pg.ensure_scheduler()
        _pg._WAKE.set()
    except Exception:
        pass
    return mode


def bg_subtitle_auto_enabled():
    """当前是否允许「后台自动」全曲/片段 GPU 字幕生成与自动纠错。默认关闭，尊重用户显式开关，不再因 KTV 界面自动开。"""
    if get_mode() != 'ktv':
        return False
    try:
        import smart_lyric as _sm_bg
        return bool(_sm_bg.get_cfg().get('auto_pregen'))
    except Exception:
        return False


def subtitle_policy():
    m = get_mode()
    bg = (m == 'ktv')
    if bg:
        note = 'K歌字幕模式（火力全开）：后台字幕预生成已开启，按队列提前备好后续歌曲的精确字幕'
    elif m == 'karaoke_hardsub':
        note = '免字幕 K歌模式：直接用画面内嵌字幕，后台高负载字幕生成已自动暂停省显卡（手动点「生成字幕」仍可用）'
    elif m == 'wallpaper':
        note = '屏保模式：专注炫酷画面与音乐，后台高负载字幕生成与自动纠错已暂停，显卡留给屏保特效'
    else:
        note = '非 K歌模式已自动暂停后台高负载字幕生成与纠错，显卡留给正常听歌（手动点「生成字幕」仍可用）'
    return {'mode': m, 'bg_auto_gen': bg, 'note': note}


# ---------------------------------------------------------------------------
# 任务二：非歌曲严格过滤（铁规：绝不混入教程/实况/攻略/助眠/模型配布/纯伴奏等非歌曲）
# ---------------------------------------------------------------------------
_EXTRA_REJECT_RX = re.compile(
    r'(游戏实况|实况解说|游戏解说|实况流程|全流程|解说：|解说:|游戏杂谈|杂谈|开箱|录播|直播回放|直播录像|'
    r'直播实况|台词向|配音向|相声|脱口秀|测评|评测|乐评|reaction|排行榜|盘点|教程|教学|配布|素材下载|'
    r'网盘转载|BB素材|绿幕素材|绿幕|抠图素材|动态壁纸素材|手机壁纸|动态壁纸|wallpaper\s*engine)', re.I)

_ACCOMP_ONLY_RX = re.compile(
    r'(纯伴奏|无人声伴奏|消音伴奏|卡拉\s*ok\s*伴奏|KTV伴奏|官方伴奏|伴奏版|伴奏带|off\s*vocal|instrumental\s*ver)',
    re.I)

_KARA_NO_VOCAL_RX = re.compile(
    r'(纯音乐|纯器乐|轻音乐|钢琴|指弹|无人声|纯伴奏|instrumental|bgm试听)', re.I)

_STRONG_SUB_TITLE_RX = re.compile(
    r'(内嵌字幕|硬字幕|CC字幕|cc字幕|字幕付|中日字幕|中文字幕|中日歌词|双语字幕|双语歌词|'
    r'歌词版|特效字幕|动态歌词|歌词字幕|字幕版)', re.I)

_SUB_SIGNAL_RX = re.compile(
    r'(字幕|歌词版|动态歌词|歌词字幕|字幕版|内嵌|纯享歌词|带歌词|lyrics?\s*video)', re.I)

_LYRIC_HINT_RX = re.compile(
    r'(内嵌字幕|硬字幕|cc\s*字幕|字幕付|中日字幕|中文字幕|中日歌词|双语字幕|双语歌词|歌词字幕|'
    r'动态歌词|滚动歌词|歌词版|字幕版|特效字幕|纯享歌词|带歌词|有歌词|附歌词|歌词同步|同步歌词|'
    r'歌词\s*(?:mv|pv|视频)|lyrics?\s*video|lyric\s*video|with\s*lyrics)', re.I)

_MV_HINT_RX = re.compile(
    r'(?<![a-zA-Z])(?:mv|pv)(?![a-zA-Z])|官方\s*mv|music\s*video', re.I)


def _tags_text(it):
    raw = it.get('tag')
    if raw is None:
        raw = it.get('tags')
    if isinstance(raw, (list, tuple)):
        return ' '.join(str(x) for x in raw if x)
    return str(raw or '')


def _hint_text(it):
    """汇总标题、标签、分区与简介文本，仅做本地字符串匹配（不联网、不抽帧）。"""
    if not isinstance(it, dict):
        return ''
    parts = [str(it.get('title') or ''), _tags_text(it), str(it.get('tname') or it.get('typename') or '')]
    for dk in ('desc', 'description', 'intro'):
        dv = it.get(dk)
        if isinstance(dv, str) and dv:
            parts.append(dv)
        elif isinstance(dv, dict):
            dt = dv.get('text') or dv.get('desc')
            if dt:
                parts.append(str(dt))
    return ' '.join(parts)


def _lyric_hint_info(it):
    """识别内嵌歌词/字幕画面提示，返回布尔标记、提示等级与加权参数。

    confirmed=已知硬字幕确认标记；lyrics=歌词/字幕版/动态歌词/lyrics video 等文字信号；
    mv=MV/PV 画面提示；none=暂无提示。字幕在左上/右上等位置时也能通过标题或简介信号识别。
    """
    if not isinstance(it, dict):
        return {'has_hardsub_hint': False, 'hint_level': 'none', 'hint_bonus': 0.0, 'hs': 0.0}
    text = _hint_text(it)
    confirmed = bool(it.get('hard_subs_confirmed') is True)
    marked = bool(it.get('hard_subs') is True)
    strong_lyric = bool(_STRONG_SUB_TITLE_RX.search(text) or _LYRIC_HINT_RX.search(text))
    lyric_sig = bool(strong_lyric or _SUB_SIGNAL_RX.search(text))
    mv_sig = bool(_MV_HINT_RX.search(text))
    if confirmed:
        return {'has_hardsub_hint': True, 'hint_level': 'confirmed', 'hint_bonus': 16.0, 'hs': 1.0}
    if marked or strong_lyric:
        return {
            'has_hardsub_hint': True,
            'hint_level': 'lyrics',
            'hint_bonus': 15.0 if marked else 13.0,
            'hs': 1.0 if marked else 0.95,
        }
    if lyric_sig:
        return {'has_hardsub_hint': True, 'hint_level': 'lyrics', 'hint_bonus': 12.0, 'hs': 0.82}
    if mv_sig:
        return {'has_hardsub_hint': True, 'hint_level': 'mv', 'hint_bonus': 10.0, 'hs': 0.62}
    if it.get('has_hardsub_hint') is True:
        saved_lv = str(it.get('hardsub_hint_level') or '')
        if saved_lv == 'mv':
            return {'has_hardsub_hint': True, 'hint_level': 'mv', 'hint_bonus': 9.0, 'hs': 0.55}
        return {'has_hardsub_hint': True, 'hint_level': 'lyrics', 'hint_bonus': 11.0, 'hs': 0.72}
    return {'has_hardsub_hint': False, 'hint_level': 'none', 'hint_bonus': 0.0, 'hs': 0.0}


_MEDLEY_RX = re.compile(
    r'(串烧|串烧合集|歌曲合集|歌单合集|热歌合集|歌曲合辑|合集串烧|组曲|连唱|连播|歌单|多首连|一小时.*(?:歌|唱)|'
    r'\d+\s*首|playlist|medley|nonstop|non-stop|\d+小时.*(?:歌|唱))',
    re.I
)


def is_medley_title(title, tag_s=''):
    """判断标题/标签是否属于多首串烧或超长歌曲合集（这类视频作为屏保/背景听歌/K歌优先保留）。"""
    return bool(_MEDLEY_RX.search(str(title or '') + ' ' + str(tag_s or '')))


def _title_for_reject(title):
    # 《歌名》里的字是歌曲本名（例如歌曲叫《台词》），不应因歌名含「台词」被误杀
    return re.sub(r'《[^》]*》', ' ', title or '')


def is_song_video(it, min_dur=35, max_dur=14400, for_karaoke=False):
    """严格判断是否为纯歌曲音频视频（True=保留，False=剔除）。独立做一票否决，避免核心音乐分区短路误判。"""
    if not isinstance(it, dict):
        return False
    if it.get('valid') is False:
        return False
    try:
        dur = music_detect.parse_sec(it.get('duration') if it.get('duration') is not None else it.get('dur'))
    except Exception:
        dur = 0.0
    if dur < float(min_dur) or dur > float(max_dur):
        return False
    title = str(it.get('title') or '')
    if not title.strip():
        return False
    tag_s = _tags_text(it)
    tname = str(it.get('tname') or it.get('typename') or '')
    hard_txt = title + ' ' + tag_s + ' ' + tname

    # 1) HARD_REJECT_RX 一票否决（教程/建模/模型配布/动作配布/ASMR/助眠/白噪音等）
    if music_detect.HARD_REJECT_RX.search(hard_txt):
        return False
    # 2) 额外非歌曲标题词（游戏实况/解说/攻略/杂谈/开箱/录播/直播回放/台词配音/相声/脱口秀/测评等）
    is_med = is_medley_title(title, tag_s)
    t_clean = _title_for_reject(title)
    soft_txt = t_clean + ' ' + tag_s
    # 串烧/歌曲合集标题里常带「排行榜」「盘点」（如年度热歌排行榜串烧），不误杀；但游戏实况/教学/ASMR 等仍严格拒绝
    if is_med:
        t_clean = t_clean.replace('排行榜', ' ').replace('盘点', ' ')
        soft_txt = soft_txt.replace('排行榜', ' ').replace('盘点', ' ')
    if _EXTRA_REJECT_RX.search(t_clean):
        return False
    for w in music_detect.SOFT_REJECT_WORDS:
        if w and w in soft_txt:
            if is_med and w in ('排行榜', '盘点'):
                continue
            return False
    # 3) 纯伴奏/消音伴奏音频本身不是「歌曲」视频
    if _ACCOMP_ONLY_RX.search(t_clean):
        return False
    # 4) 鬼畜搞笑无明确歌曲标签的剔除
    if any(w in hard_txt for w in music_detect.GHOST_WORDS):
        if not re.search(r'(翻唱|歌曲|纯享|音乐|\bcover\b)', hard_txt, re.I):
            return False
    # 5) 多首串烧/超长歌曲合集：用户明确要求最优先保留（适合连续背景听歌与K歌），不剔除
    if for_karaoke and _KARA_NO_VOCAL_RX.search(t_clean):
        return False

    # 6) 调 music_detect.score_music 综合判定
    ms = music_detect.score_music(it)
    if ms.get('is_music'):
        return True
    sc = int(ms.get('score') or 0)
    if ms.get('is_likely') and sc >= 50:
        return True
    # 强歌曲标题/标签证据兜底（如「【翻唱】アイドル」或跨分区 MMD/GMV/MV 但标签不全时）
    if sc >= 34 and re.search(r'(翻唱|\bcover\b|\bmv\b|\bpv\b|\bmmd\b|\bgmv\b|\bamv\b|官方\s*mv|主题曲|片尾曲|片头曲)', title + ' ' + tag_s, re.I):
        # 排除明显非音乐分区且非音乐类 tname 的（游戏区只有 GMV 已在上方覆盖）
        if tname and tname in ('游戏日常', '单机游戏', '电子竞技', '手机游戏', '搞笑', '日常', '生活记录', '美食'):
            return False
        return True
    return False


def _norm_song_title(title):
    s = str(title or '')
    if is_medley_title(s, ''):
        core = re.sub(r'[^0-9a-z\u3040-\u30ff\u4e00-\u9fff]', '', s.lower())
        return 'medley:' + core[:80]
    m = re.search(r'《([^《》]{2,40})》', s)
    if m:
        core = m.group(1)
    else:
        # 去掉前缀标签括号（如【中日字幕】【翻唱】[MMD]），保留主体歌名部分
        s2 = re.sub(r'【[^】]*】', ' ', s)
        s2 = re.sub(r'\[[^\]]*\]', ' ', s2)
        s2 = re.sub(r'（[^）]*(?:字幕|翻唱|MV|mv|4k|4K|完整版|纯享)[^）]*）', ' ', s2)
        core = s2
    core = core.lower()
    core = re.sub(r'^(ai翻唱|翻唱|cover|完整版|纯享版)', '', core)
    core = re.sub(r'[^0-9a-z\u3040-\u30ff\u4e00-\u9fff]', '', core)
    return core[:40]


def _norm_upper(upper):
    return re.sub(r'\s+', '', str(upper or '')).lower()


def _dedup_songs(items):
    """同曲近似版本去重（标题归一化相同且同歌手或时长差 <3.5s，或同 key），保留先出现的高分条目。"""
    out = []
    for it in items:
        k = it.get('key')
        nt = _norm_song_title(it.get('title'))
        nu = _norm_upper(it.get('upper'))
        try:
            dur = float(it.get('duration') or 0)
        except Exception:
            dur = 0.0
        dup = False
        for old in out:
            if old.get('key') == k:
                dup = True
                break
            if nt and len(nt) >= 2 and nt == old.get('_nt'):
                same_u = bool(nu and nu == old.get('_nu'))
                try:
                    od = float(old.get('duration') or 0)
                except Exception:
                    od = 0.0
                if same_u or abs(dur - od) <= 3.5:
                    dup = True
                    break
        if not dup:
            it['_nt'] = nt
            it['_nu'] = nu
            out.append(it)
    for it in out:
        it.pop('_nt', None)
        it.pop('_nu', None)
    return out


# ---------------------------------------------------------------------------
# 本地喜好画像（只读本地文件与 sqlite，绝不联网、不写库）
# ---------------------------------------------------------------------------
def _read_history_stats():
    play_map = {}      # bv -> {'cnt', 'last_ts', 'title', 'upper', 'dur'}
    like_set = set()
    fav_set = set()
    dbp = None
    try:
        dbp = paths.db_path()
    except Exception:
        dbp = os.path.join(_root(), 'play_history.db')
    if dbp and os.path.isfile(dbp):
        con = None
        try:
            con = sqlite3.connect('file:%s?mode=ro' % dbp.replace('\\', '/'), uri=True, timeout=2.0)
            cur = con.cursor()
            try:
                rows = cur.execute(
                    "SELECT bvid, title, upper, dur, ts FROM events WHERE act='play' AND bvid IS NOT NULL ORDER BY ts ASC"
                ).fetchall()
                for bv, title, upper, dur, ts in rows:
                    if not bv:
                        continue
                    ent = play_map.setdefault(bv, {'cnt': 0, 'last_ts': 0, 'title': '', 'upper': '', 'dur': 0})
                    ent['cnt'] += 1
                    try:
                        tsv = float(ts or 0)
                    except Exception:
                        tsv = 0.0
                    if tsv >= ent['last_ts']:
                        ent['last_ts'] = tsv
                        if title:
                            ent['title'] = str(title)
                        if upper:
                            ent['upper'] = str(upper)
                        if dur:
                            ent['dur'] = dur
            except Exception:
                pass
            try:
                for (bv,) in cur.execute("SELECT DISTINCT bvid FROM events WHERE act='like' AND bvid != ''").fetchall():
                    if bv:
                        like_set.add(bv)
                for (bv,) in cur.execute("SELECT DISTINCT bvid FROM events WHERE act='fav' AND bvid != ''").fetchall():
                    if bv:
                        fav_set.add(bv)
            except Exception:
                pass
        except Exception:
            pass
        finally:
            if con is not None:
                try:
                    con.close()
                except Exception:
                    pass
    return play_map, like_set, fav_set


def _load_json_items_any(path):
    d = _read_json(path, None)
    if isinstance(d, list):
        return d
    if isinstance(d, dict):
        for kk in ('items', 'list', 'data'):
            if isinstance(d.get(kk), list):
                return d[kk]
    return []


_AFFINITY_KEYWORDS = [
    '翻唱', '日语翻唱', '古风', '戏腔', '摇滚', '电子', '电音', '流行', '说唱', '民谣', '治愈', '高燃', '燃向',
    'MMD', 'GMV', 'AMV', '手书', 'PV', 'MV', 'VOCALOID', '初音', '洛天依', '虚拟歌姬', 'ACG', '二次元', '动漫',
    '原神', '崩坏', '星穹铁道', '明日方舟', '东方', '舰', '孤独摇滚', '轻音', 'YOASOBI', 'LiSA', '米津玄师',
    'Aimer', 'Eve', '米山舞', 'AI翻唱', '日语', '华语', '粤语', '英文歌', 'phonk', 'Phonk', '甜歌',
]


def _build_preference_context():
    """汇总 library.json 收藏、play_history.db 重复播放、profiles 互动/收藏、自建歌单与标签联想权重。"""
    import collections
    play_map, like_set, fav_ev_set = _read_history_stats()
    fav_bvs = set()
    music_fav_bvs = set()
    folder_cnt = collections.Counter()
    raw_lib_items = []
    folders_by_id = {}

    lib_p = os.path.join(_root(), 'library.json')
    lib_doc = _read_json(lib_p, {})
    if isinstance(lib_doc, dict):
        for f in (lib_doc.get('folders') or []):
            if isinstance(f, dict) and f.get('id') is not None:
                folders_by_id[str(f.get('id'))] = str(f.get('name') or '')
        raw_lib_items = list(lib_doc.get('items') or [])
    elif isinstance(lib_doc, list):
        raw_lib_items = list(lib_doc)

    lib_items_clean = []
    for it in raw_lib_items:
        if not isinstance(it, dict) or not it.get('bvid'):
            continue
        if it.get('valid') is False:
            continue
        bv = str(it.get('bvid'))
        _remember_meta(it)
        lib_items_clean.append(it)
        fids = []
        if it.get('folder_id'):
            fids.append(it.get('folder_id'))
        for fid in (it.get('folders') or []):
            if fid not in fids:
                fids.append(fid)
        fnames = []
        if it.get('folder_name'):
            fnames.append(str(it.get('folder_name')))
        for fn in (it.get('folder_names') or []):
            if fn:
                fnames.append(str(fn))
        for fid in fids:
            fn = folders_by_id.get(str(fid))
            if fn:
                fnames.append(fn)
            folder_cnt[bv] += 1
        is_fav = bool(it.get('fav_time') or fids or fnames or it.get('folder_name'))
        if is_fav:
            fav_bvs.add(bv)
        fn_all = ' '.join(fnames) + ' ' + str(it.get('cat') or '')
        if is_fav and ('音乐' in fn_all or str(it.get('cat') or '').lower() == 'music' or 'music' in str(it.get('folder_name') or '').lower()):
            music_fav_bvs.add(bv)

    # 历史库互动（点赞/收藏）与 profiles 目录下的互动、收藏夹、稍后再看
    interact_bvs = set()
    coin_bvs = set()
    watch_bvs = set()
    prof_items = []
    prof_roots = []
    try:
        pd = paths.profiles_dir()
        if pd and os.path.isdir(pd):
            prof_roots.append(pd)
    except Exception:
        pass
    alt_pd = os.path.join(_root(), 'profiles')
    if os.path.isdir(alt_pd) and alt_pd not in prof_roots:
        prof_roots.append(alt_pd)
    for proot in prof_roots:
        try:
            subs = os.listdir(proot)
        except Exception:
            continue
        for sub in subs:
            pdir = os.path.join(proot, sub)
            if not os.path.isdir(pdir) or sub in ('avatars', 'tmp'):
                continue
            inter = _read_json(os.path.join(pdir, 'interactions.json'), None)
            iitems = []
            if isinstance(inter, dict):
                iitems = inter.get('items') or []
            elif isinstance(inter, list):
                iitems = inter
            for x in iitems or []:
                if not isinstance(x, dict):
                    continue
                bv = str(x.get('bvid') or '').strip()
                if not bv:
                    continue
                act = str(x.get('action') or x.get('type') or '').lower()
                if act in ('like', 'thumb'):
                    interact_bvs.add(bv)
                elif act == 'coin':
                    coin_bvs.add(bv)
                elif act in ('fav', 'collect', 'favorite'):
                    fav_bvs.add(bv)
            wl = _load_json_items_any(os.path.join(pdir, 'watchlater.json'))
            for x in wl:
                if isinstance(x, dict) and x.get('bvid'):
                    watch_bvs.add(str(x.get('bvid')))
            plib = _load_json_items_any(os.path.join(pdir, 'library.json'))
            for x in plib:
                if isinstance(x, dict) and x.get('bvid'):
                    bv = str(x.get('bvid'))
                    _remember_meta(x)
                    fav_bvs.add(bv)
                    prof_items.append(x)

    # 用户自建歌单 local_playlists.json（list 或 dict 结构兼容）
    local_pl_bvs = set()
    local_tracks = []
    lp_doc = _read_json(os.path.join(_root(), 'local_playlists.json'), None)
    pl_lists = []
    if isinstance(lp_doc, list):
        pl_lists = lp_doc
    elif isinstance(lp_doc, dict):
        for k, v in lp_doc.items():
            if isinstance(v, dict):
                v = dict(v)
                v.setdefault('id', k)
                pl_lists.append(v)
            elif isinstance(v, list):
                pl_lists.append({'id': k, 'name': k, 'tracks': v})
    for pl in pl_lists:
        if not isinstance(pl, dict):
            continue
        tracks = pl.get('tracks') or pl.get('items') or []
        if not isinstance(tracks, list):
            continue
        for tr in tracks:
            if not isinstance(tr, dict):
                continue
            bv = str(tr.get('bvid') or tr.get('key') or '').strip()
            if bv:
                local_pl_bvs.add(bv.split('#')[0])
                local_tracks.append(tr)

    like_all = set(like_set) | interact_bvs
    fav_all = fav_bvs | fav_ev_set

    # 标签/分区/UP主 行为联想：根据用户播放历史的次数与最近程度统计常听分区、UP主、题材关键词
    tid_aff = collections.Counter()
    tname_aff = collections.Counter()
    upper_aff = collections.Counter()
    kw_aff = collections.Counter()
    bv_to_items = {}
    for it in lib_items_clean + prof_items:
        bv = str(it.get('bvid'))
        if bv not in bv_to_items:
            bv_to_items[bv] = it

    now_ms = time.time() * 1000.0
    for bv, ent in play_map.items():
        w = min(10.0, float(ent.get('cnt') or 1))
        age_d = max(0.0, (now_ms - float(ent.get('last_ts') or 0)) / 86400000.0)
        rec_w = w * (1.0 if age_d <= 14 else (0.7 if age_d <= 45 else 0.45))
        base_it = bv_to_items.get(bv) or {}
        tid = base_it.get('tid') or 0
        tname = str(base_it.get('tname') or '')
        up = str(ent.get('upper') or base_it.get('upper') or '').strip()
        title = str(ent.get('title') or base_it.get('title') or '')
        if tid:
            tid_aff[int(tid)] += rec_w
        if tname:
            tname_aff[tname] += rec_w
        if up:
            upper_aff[up] += rec_w
        for kw in _AFFINITY_KEYWORDS:
            if kw.lower() in title.lower():
                kw_aff[kw] += rec_w

    max_upper = max(list(upper_aff.values()) or [1.0]) or 1.0
    max_kw = max(list(kw_aff.values()) or [1.0]) or 1.0
    max_tid = max(list(tid_aff.values()) or [1.0]) or 1.0

    return {
        'play_map': play_map, 'like_set': like_all, 'coin_bvs': coin_bvs, 'fav_bvs': fav_all,
        'music_fav_bvs': music_fav_bvs, 'folder_cnt': folder_cnt, 'local_pl_bvs': local_pl_bvs,
        'watch_bvs': watch_bvs, 'lib_items': lib_items_clean, 'prof_items': prof_items,
        'local_tracks': local_tracks, 'tid_aff': tid_aff, 'tname_aff': tname_aff, 'upper_aff': upper_aff,
        'kw_aff': kw_aff, 'max_upper': max_upper, 'max_kw': max_kw, 'max_tid': max_tid,
        'now_ms': now_ms,
    }


def _fetch_network_candidates(max_queries=4):
    """仅当本地纯歌曲候选不足时，少量请求 B 站公开搜索高播放列表直接组装轻量 item（绝不逐首 item_from_bvid）。"""
    out = []
    try:
        import app
    except Exception:
        return out
    kws = [('翻唱 MMD', '31'), ('GMV 高燃混剪', '121'), ('手书 原创曲', '47'), ('官方MV 中日字幕', '193')]
    for kw, tid_s in kws[:max(0, int(max_queries))]:
        try:
            op, _ = app.build_opener(app.full_cookie())
            url = ('https://api.bilibili.com/x/web-interface/search/type?search_type=video&keyword=%s'
                   '&order=click&page=1' % urllib.parse.quote(kw))
            j = app.jget(op, url, timeout=10, retries=1)
            if not isinstance(j, dict) or j.get('code') != 0:
                continue
            for x in ((j.get('data') or {}).get('result') or [])[:30]:
                if not isinstance(x, dict):
                    continue
                bv = str(x.get('bvid') or '').strip()
                if not bv.startswith('BV'):
                    continue
                title = re.sub(r'</?em[^>]*>', '', str(x.get('title') or ''))
                pic = str(x.get('pic') or '')
                if pic.startswith('//'):
                    pic = 'https:' + pic
                play = x.get('play')
                try:
                    play_n = int(play)
                except Exception:
                    try:
                        play_n = int(float(str(play).replace('万', '')) * (10000 if '万' in str(play) else 1))
                    except Exception:
                        play_n = 0
                try:
                    tid_v = int(x.get('typeid') or int(tid_s))
                except Exception:
                    tid_v = int(tid_s)
                it = {
                    'key': bv, 'bvid': bv, 'title': title, 'upper': str(x.get('author') or ''),
                    'duration': int(music_detect.parse_sec(x.get('duration')) or 0),
                    'cover': pic, 'play': play_n, 'like': x.get('like') or 0,
                    'coin': x.get('coin') or 0, 'favorite': x.get('favorites') or x.get('favorite') or 0,
                    'danmaku': x.get('video_review') or x.get('danmaku') or 0,
                    'tid': tid_v, 'tname': str(x.get('typename') or ''), 'tag': str(x.get('tag') or ''),
                    '_from_net': True,
                }
                out.append(it)
        except Exception:
            continue
        time.sleep(0.2)
    return out


# ---------------------------------------------------------------------------
# 任务二：四维评分与屏保歌单生成
# ---------------------------------------------------------------------------
def _to_int(v):
    try:
        if v is None:
            return 0
        if isinstance(v, str):
            s = v.strip()
            if '万' in s:
                return int(float(s.replace('万', '')) * 10000)
            return int(float(s))
        return int(v)
    except Exception:
        return 0


def _score_candidate(it, pctx):
    """四维评分：喜好 40% + 热度数据 25% + 炫酷画面 25% + 内嵌字幕信号 10%。"""
    bv = str(it.get('bvid') or '')
    key = _canon_key(it)
    title = str(it.get('title') or '')
    upper = str(it.get('upper') or '')
    tname = str(it.get('tname') or it.get('typename') or '')
    tag_s = _tags_text(it)
    text = title + ' ' + tag_s + ' ' + tname
    try:
        tid = int(it.get('tid') or it.get('typeid') or 0)
    except Exception:
        tid = 0
    dur = int(round(music_detect.parse_sec(it.get('duration'))))

    reasons = []
    pc_ent = pctx['play_map'].get(bv) or {}
    pc = int(pc_ent.get('cnt') or 0)

    # 1) 喜好分（0~1）
    p = 0.0
    if pc > 0:
        p += 0.56 * min(1.0, math.log1p(pc) / math.log1p(12))
        age_d = max(0.0, (pctx['now_ms'] - float(pc_ent.get('last_ts') or 0)) / 86400000.0)
        if age_d <= 14:
            p += 0.06
        if pc >= 2:
            reasons.append('反复播放%d次' % pc)
        else:
            reasons.append('播放历史')
    if bv in pctx['fav_bvs']:
        if bv in pctx['music_fav_bvs']:
            p += 0.34
            reasons.append('音乐收藏夹')
        else:
            p += 0.27
            reasons.append('收藏夹')
    if bv in pctx['like_set'] or bv in pctx['coin_bvs']:
        p += 0.14
        reasons.append('点赞投币')
    if bv in pctx['local_pl_bvs']:
        p += 0.13
        reasons.append('自建歌单')
    elif bv in pctx['watch_bvs']:
        p += 0.05

    aff = 0.0
    up_val = pctx['upper_aff'].get(upper, 0.0) / pctx['max_upper']
    if up_val > 0.18:
        aff += 0.07 * min(1.0, up_val * 2.0)
    tid_val = pctx['tid_aff'].get(tid, 0.0) / pctx['max_tid']
    tname_val = pctx['tname_aff'].get(tname, 0.0) / max(1.0, max(list(pctx['tname_aff'].values()) or [1.0]))
    aff += 0.05 * max(tid_val, tname_val)
    kw_hit = 0.0
    for kw, val in pctx['kw_aff'].items():
        if kw.lower() in text.lower():
            kw_hit = max(kw_hit, val / pctx['max_kw'])
    aff += 0.06 * min(1.0, kw_hit * 2.0)
    aff = min(0.18, aff)
    p += aff
    if aff >= 0.11 and not reasons and pc == 0:
        reasons.append('口味相近联想')
    elif up_val >= 0.6 and pc == 0 and '口味相近联想' not in reasons and aff >= 0.08:
        reasons.append('常听UP主')
    pref = max(0.0, min(1.0, p))

    # 2) 热度/数据分（0~1）
    st = it.get('stat') if isinstance(it.get('stat'), dict) else {}
    play = _to_int(it.get('play') or it.get('view') or it.get('play_count') or st.get('view'))
    like = _to_int(it.get('like') or st.get('like'))
    coin = _to_int(it.get('coin') or st.get('coin'))
    fav = _to_int(it.get('favorite') or st.get('favorite'))
    dm = _to_int(it.get('danmaku') or st.get('danmaku'))
    if play > 0:
        h = 0.85 * min(1.0, math.log10(max(10.0, float(play))) / 6.0)
        # 互动率（点赞/投币/收藏/弹幕 相对播放量的口碑加成，封顶 0.15）
        eng = min(0.15, (like * 1.0 + coin * 1.3 + fav * 1.2 + dm * 0.2) / max(1000.0, play) * 1.5)
        hot = min(1.0, h + eng)
        if play >= 300000:
            reasons.append('高热度')
        elif play >= 80000:
            reasons.append('热度不错')
    else:
        fc = pctx['folder_cnt'].get(bv, 0) or min(1, len(it.get('folders') or []) if isinstance(it.get('folders'), list) else 0)
        hot = min(1.0, 0.45 + min(0.15, fc * 0.03) + min(0.2, pc * 0.018))
    pref_tag_hot = hot

    # 3) 炫酷剪辑画面分（0~1）
    is_mmd = (tid == 25 or tname == 'MMD' or re.search(r'\bmmd\b', text, re.I) is not None)
    is_gmv = (tid == 121 or tname == 'GMV' or re.search(r'\bgmv\b', text, re.I) is not None)
    is_amv = (tid == 24 or tname in ('AMV', 'MAD') or re.search(r'\b(amv|mad)\b|动漫混剪', text, re.I) is not None)
    is_hand = (tid == 47 or '手书' in text)
    is_mv = (tid == 193 or tname in ('MV', 'MV·PV') or re.search(r'(?<![a-zA-Z])(mv|pv)(?![a-zA-Z])|官方\s*MV|特效字幕', text, re.I) is not None)
    visual_label = ''
    if is_mmd:
        cool = 0.95
        visual_label = 'MMD炫酷画面'
    elif is_gmv:
        cool = 0.92
        visual_label = 'GMV高燃混剪'
    elif is_amv:
        cool = 0.88
        visual_label = 'AMV高燃剪辑'
    elif is_hand:
        cool = 0.74
        visual_label = '手书画面'
    elif is_mv:
        cool = 0.80
        visual_label = 'MV/PV画面'
    else:
        cool = 0.30

    if re.search(r'(高燃|混剪|踩点|炫酷|特效拉满)', text) and not is_mmd and not is_gmv:
        cool = min(1.0, max(cool, 0.76) + 0.06)
        if not visual_label:
            visual_label = '高燃混剪'
    if re.search(r'(4K|4k|60帧|60fps|HDR|8K)', text):
        cool = min(1.0, cool + 0.05)
    # 纯音频波形/纯录音棚试听无 MV 画面的适当降权（保留听歌喜好分，但屏保炫酷分压低）
    static_audio = re.search(r'(音乐可视化|音频可视化|波形可视化|频谱可视化|录音棚试听|纯音频)', title) and not (is_mmd or is_gmv or is_amv or is_mv)
    if static_audio:
        cool = min(cool, 0.15)
        visual_label = ''
    if re.search(r'(纯音乐|轻音乐)', text) and not (is_mmd or is_gmv or is_amv or is_mv):
        cool = max(0.1, cool - 0.08)
    if visual_label:
        reasons.append(visual_label)
    cool = max(0.0, min(1.0, cool))

    # 4) 现成内嵌字幕/歌词画面信号分（0~1）与显式加分（不压过串烧 +32/+42 的主优先级）
    hinfo = _lyric_hint_info(it)
    hs = float(hinfo['hs'])
    hint_level = hinfo['hint_level']
    hard_subs = True if hint_level in ('confirmed', 'lyrics') else None
    if hint_level == 'confirmed':
        reasons.append('硬字幕已确认')
    elif hint_level == 'lyrics':
        reasons.append('自带歌词字幕' if hs >= 0.9 else '歌词字幕信号')
    elif hint_level == 'mv':
        reasons.append('MV歌词画面候选')

    mix_bonus = 0.0
    if is_medley_title(title, tag_s):
        mix_bonus += 32.0
        if dur >= 1800:
            mix_bonus += 10.0
            reasons.insert(0, '超长歌曲合集优先')
        else:
            reasons.insert(0, '串烧合集优先')
    # 歌词画面加分与串烧加分叠加（带字幕串烧双重加分），串烧基础加分仍明显高于歌词提示加分
    sub_bonus = float(hinfo['hint_bonus'])
    score = min(150.0, round(100.0 * (0.40 * pref + 0.25 * pref_tag_hot + 0.25 * cool + 0.10 * hs)
                             + mix_bonus + sub_bonus, 2))

    kara_ok = is_song_video(it, min_dur=35, max_dur=14400, for_karaoke=True)
    if not kara_ok:
        kara_level, kara_tier = 'none', 0
    elif hint_level == 'confirmed':
        kara_level, kara_tier = 'confirmed', 4
    elif hint_level == 'lyrics':
        kara_level, kara_tier = 'lyrics', 3
    elif hint_level == 'mv':
        kara_level, kara_tier = 'mv', 2
    else:
        kara_level, kara_tier = 'fallback', 1
    # 生成简洁中文理由（去重，最多 4 个短语）
    clean_reasons = []
    for r in reasons:
        if r and r not in clean_reasons:
            clean_reasons.append(r)
    reason_str = '·'.join(clean_reasons[:4]) if clean_reasons else '曲风匹配'

    tags_summary = tname or (tag_s.split()[0] if tag_s.split() else '')
    if tag_s:
        top_tags = [x for x in re.split(r'[,，\s]+', tag_s) if x and not x.lower() == tname.lower()][:2]
        if top_tags:
            tags_summary = (tname + '·' if tname else '') + '·'.join(top_tags)

    cover = str(it.get('cover') or it.get('pic') or '')
    if cover.startswith('//'):
        cover = 'https:' + cover

    return {
        'key': key,
        'bvid': bv,
        'title': title,
        'upper': upper,
        'duration': dur,
        'cover': cover,
        'reason': reason_str,
        'reason_score': score,
        'hard_subs': hard_subs,
        'hard_subs_confirmed': bool(hint_level == 'confirmed'),
        'has_hardsub_hint': bool(hinfo['has_hardsub_hint']),
        'hardsub_hint_level': hint_level,
        'kara_candidate': bool(kara_ok),
        'kara_candidate_level': kara_level,
        'kara_candidate_tier': kara_tier,
        'tags_summary': tags_summary or '',
        'tid': tid,
        'cid': it.get('cid') or 0,
        'page': int(it.get('page') or 1),
        '_pref': round(pref, 3),
        '_hot': round(hot, 3),
        '_cool': round(cool, 3),
        '_hs': round(hs, 3),
        '_play_cnt': pc,
        '_has_fav': bv in pctx['fav_bvs'],
    }




def _listen_allowed(it, scene=None, entry=None):
    """听歌内容筛选 gate（默认开；BM_LISTENING_FILTER=0 可关；异常一律放行）。"""
    if str(os.environ.get('BM_LISTENING_FILTER', '1')).strip().lower() in ('0', 'false', 'off', 'no'):
        return True
    try:
        import listening_suitability as _ls
        return bool(_ls.is_allowed(it, scene=scene or 'normal_listen', entry=entry))
    except Exception:
        return True


def _gather_scored_candidates(pctx, target_count=40, max_network_queries=8):
    """从本地库 + 历史播放 + 收藏/歌单构建候选池，严格过滤非歌曲后评分。"""
    pool = {}

    def _add(it):
        if not isinstance(it, dict):
            return
        bv = str(it.get('bvid') or '').strip()
        if not bv:
            k0 = str(it.get('key') or '').strip()
            m = re.search(r'BV[0-9A-Za-z]{10}', k0)
            bv = m.group(0) if m else ''
        if not bv:
            return
        it = dict(it)
        it['bvid'] = bv
        k = _canon_key(it)
        # 收藏夹/历史原始来源标记补齐
        if bv in pctx['local_pl_bvs'] and not it.get('duration'):
            pass
        pool.setdefault(k, it)

    for it in pctx['lib_items']:
        _add(it)
    for it in pctx['prof_items']:
        k = _canon_key(it)
        if k not in pool:
            _add(it)
    # 播放历史里独有的曲目（不在收藏库里的历史播放歌曲）也纳入候选
    for bv, ent in pctx['play_map'].items():
        if bv not in {str(x.get('bvid')) for x in pool.values()}:
            _add({'key': bv, 'bvid': bv, 'title': ent.get('title') or '', 'upper': ent.get('upper') or '',
                  'duration': ent.get('dur') or 0, 'tid': 0, 'tname': ''})
    # 自建歌单曲目补齐（含库内自建歌单独有字段）
    for tr in pctx['local_tracks']:
        k = _canon_key(tr)
        if k not in pool:
            _add(tr)

    # 本地严格过滤（纯歌曲含多首串烧/超长歌曲合集，时长上限 4 小时）
    filtered = []
    for it in pool.values():
        if is_song_video(it, min_dur=35, max_dur=14400, for_karaoke=False) and _listen_allowed(it):
            filtered.append(it)

    # 本地优质候选不足 target_count*2 时，少量联网补充高热度 MV/MMD/GMV（不逐首请求详情）
    net_q = 0
    if len(filtered) < max(int(target_count * 2), 30) and max_network_queries > 0:
        nq = min(4, int(max_network_queries))
        net_q = nq
        for it in _fetch_network_candidates(nq):
            _remember_meta(it)
            if is_song_video(it, min_dur=35, max_dur=14400, for_karaoke=False) and _listen_allowed(it):
                k = _canon_key(it)
                if k not in pool:
                    pool[k] = it
                    filtered.append(it)

    scored = [_score_candidate(it, pctx) for it in filtered]
    scored.sort(key=lambda x: (-x['reason_score'], -x['_play_cnt']))
    try:
        scored = _apply_sources_filter(scored, pctx)
    except Exception:
        pass
    deduped = _dedup_songs(scored)
    return deduped, len(pool), net_q


def generate_wallpaper_playlist(target_count=40, max_network_queries=8, max_wall_visual_checks=None, progress_cb=None, save=True):
    """生成屏保精选歌单并持久化到 paths.root_dir()/curated_playlists/wallpaper_playlist.json。

    屏保歌单本身也有意精选画面自带内嵌歌词字幕的 MV：除标题提示外，对高分候选做全画面多区域
    像素视觉确认（左上/右上/中部/底部均算，纯 CPU 零 OCR），确认曲目加分并预留约 55% 名额。
    """
    target_count = max(1, int(target_count or 40))
    if progress_cb:
        progress_cb('正在分析收藏与历史喜好', 2, '')
    pctx = _build_preference_context()
    if progress_cb:
        progress_cb('过滤非歌曲与四维评分排序', 8, '')
    deduped, pool_size, net_q = _gather_scored_candidates(pctx, target_count=max(target_count * 2, 56),
                                                          max_network_queries=max_network_queries)

    # 全画面视觉确认内嵌字幕（优先检测标题/MV 带歌词信号的高分候选，并行 3 线程低清彩色抽帧）
    max_vis = int(max_wall_visual_checks if max_wall_visual_checks is not None else min(max(target_count * 2, 24), 34))
    max_vis = max(0, min(48, max_vis))
    vis_pool = []
    for it in deduped:
        if max_vis and len(vis_pool) >= max_vis:
            break
        # 优先有歌词/字幕或 MV 画面信号的候选进入视觉确认池
        lv = str(it.get('hardsub_hint_level') or '')
        if it.get('has_hardsub_hint') or lv in ('lyrics', 'mv') or re.search(r'(MV|PV|歌词|字幕|lyrics)', str(it.get('title') or ''), re.I):
            vis_pool.append(it)
    vis_by_key = {}
    if max_vis:
        # 若标题提示候选不足 max_vis，按综合分补足到检测池
        for it in deduped:
            if len(vis_pool) >= max_vis:
                break
            if it not in vis_pool:
                vis_pool.append(it)
        if progress_cb:
            progress_cb('正在全画面视觉确认内嵌歌词字幕（0/%d）' % len(vis_pool), 10, '')
        from concurrent.futures import ThreadPoolExecutor, as_completed
        pool_map = {it.get('key'): it for it in vis_pool}
        done_vis = 0
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix='wall-hs') as ex:
            futs = {ex.submit(detect_hardsub_full, dict(it), max(6, min(8, max_vis and 7 or 6))): it.get('key') for it in vis_pool}
            for fut in as_completed(futs):
                k = futs[fut]
                try:
                    r = fut.result()
                except Exception as e:
                    r = {'ok': False, 'has': False, 'conf': 0.0, 'reason': '异常 %s' % str(e)[:40]}
                vis_by_key[k] = r
                done_vis += 1
                if progress_cb and (done_vis % 2 == 0 or done_vis == len(vis_pool)):
                    ok_n = sum(1 for x in vis_by_key.values() if x.get('has'))
                    progress_cb('全画面视觉确认硬字幕 %d/%d（已确认 %d 首）' % (done_vis, len(vis_pool), ok_n),
                                10 + int(12.0 * done_vis / max(1, len(vis_pool))),
                                (pool_map.get(k) or {}).get('title') or '')

    confirmed_keys = set()
    for it in deduped:
        r = vis_by_key.get(it.get('key'))
        if r and r.get('has'):
            it['hard_subs_confirmed'] = True
            it['hard_subs'] = True
            it['has_hardsub_hint'] = True
            it['hardsub_hint_level'] = 'confirmed'
            it['hard_sub_confidence'] = round(float(r.get('conf') or 0.0), 3)
            if r.get('zone'):
                it['subtitle_zone'] = r['zone']
            it['reason_score'] = min(170.0, float(it.get('reason_score') or 50) + 22.0)
            zcn = _ZONE_CN.get(r.get('zone'), '')
            extra_r = '全屏硬字幕已确认' + ('(%s)' % zcn if zcn else '')
            rs = str(it.get('reason') or '')
            if extra_r not in rs:
                it['reason'] = (extra_r + '·' + rs) if rs else extra_r
            confirmed_keys.add(it.get('key'))
        elif r is not None:
            # 已视觉检测但未确认：保留原有标题信号等级但不再冒充 confirmed
            it['hard_subs_confirmed'] = False
    # 视觉确认后重排综合分（串烧仍保留 +32/+42 优先级，叠加字幕确认 +22 形成双重加分）
    deduped.sort(key=lambda x: -float(x.get('reason_score') or 0))

    # 多样性 + 已视觉确认歌词画面名额预留（默认最多 55% 名额给硬字幕确认 MV；不足则由高分项补齐）
    hint_total = len(confirmed_keys)
    hint_quota = min(hint_total, max(1, int(round(target_count * 0.55))))
    picked = []
    for cap in (4, 8, 999999):
        picked = []
        picked_keys = set()
        up_counts = {}
        hints_picked = 0
        while len(picked) < target_count:
            slots_left = target_count - len(picked)
            hints_needed = max(0, hint_quota - hints_picked)
            must_hint = hints_needed > 0 and hints_needed >= slots_left
            chosen = None
            for want_hint in ((True, False) if must_hint else (False,)):
                for it in deduped:
                    k = it.get('key')
                    if k in picked_keys:
                        continue
                    if want_hint and (k not in confirmed_keys):
                        continue
                    u = _norm_upper(it.get('upper'))
                    if up_counts.get(u, 0) >= cap:
                        continue
                    chosen = it
                    break
                if chosen is not None:
                    break
            if chosen is None:
                break
            picked.append(chosen)
            picked_keys.add(chosen.get('key'))
            u = _norm_upper(chosen.get('upper'))
            up_counts[u] = up_counts.get(u, 0) + 1
            if chosen.get('key') in confirmed_keys:
                hints_picked += 1
        if len(picked) >= target_count:
            break

    for it in picked:
        it.pop('_nt', None)
    wall_doc = {
        'name': '屏保精选歌单',
        'kind': 'wallpaper',
        'updated_at': time.time(),
        'count': len(picked),
        'source_pool_size': pool_size,
        'network_queries': net_q,
        'items': picked,
    }
    if save:
        _write_json_atomic(_wall_path(), wall_doc)
    if progress_cb:
        progress_cb('屏保歌单已生成（%d 首）' % len(picked), 25, '')
    return wall_doc


def get_wall_playlist():
    """读取屏保歌单 items（不存在或异常返回空列表）。"""
    d = _read_json(_wall_path(), {}) or {}
    items = d.get('items')
    return list(items) if isinstance(items, list) else []


def get_kara_playlist():
    """读取 K 歌歌单 items（不存在或异常返回空列表）。"""
    d = _read_json(_kara_path(), {}) or {}
    items = d.get('items')
    return list(items) if isinstance(items, list) else []


# ---------------------------------------------------------------------------
# 任务三：画面硬字幕视觉初筛（纯 CPU 灰度像素分析，零 OCR、零 GPU）
# ---------------------------------------------------------------------------
def _analyze_bottom_hardsub(buf, nf):
    """分析 320x180 灰度帧序列的底部字幕带行投影特征，返回 (has, conf, reason)。"""
    W, H, FB = 320, 180, 57600
    if nf < 3 or len(buf) < nf * FB:
        return False, 0.0, '有效抽帧不足（%d 帧）' % nf
    ys_sub = list(range(122, 159))   # 0.68*180 ≈ 122 到 0.88*180 ≈ 158
    ys_ref = list(range(45, 81))     # 0.25*180 到 0.45*180 参考区
    nb = len(ys_sub)
    profs = []
    g_ratios = []
    row_bright_frames = []
    for fi in range(nf):
        base = fi * FB
        rg_list = []
        rb_list = []
        for y in ys_sub:
            off = base + y * W
            row = buf[off:off + W]
            g = 0
            for x in range(40, 279):
                d = row[x + 1] - row[x]
                g += d if d >= 0 else -d
            b = 0
            roff = base + (y - 2) * W
            rprev = buf[roff:roff + W]
            for x in range(40, 280):
                v = row[x]
                d = v - rprev[x]
                if v >= 172 and (d if d >= 0 else -d) >= 36:
                    b += 1
            rg_list.append(float(g))
            rb_list.append(float(b))
        ref_g = 0.0
        for y in ys_ref:
            off = base + y * W
            row = buf[off:off + W]
            for x in range(40, 279):
                d = row[x + 1] - row[x]
                ref_g += d if d >= 0 else -d
        sub_g_mean = sum(rg_list) / nb
        ref_g_mean = ref_g / len(ys_ref)
        g_ratios.append(sub_g_mean / max(600.0, ref_g_mean))
        row_bright_frames.append(rb_list)
        # 3 行平滑后归一化为行投影向量
        sm = []
        for i in range(nb):
            lo = max(0, i - 1)
            hi = min(nb, i + 2)
            sm.append(sum(rg_list[lo:hi]) / (hi - lo))
        tot = sum(sm) or 1.0
        profs.append([v / tot for v in sm])

    m = nb
    avg = [sum(p[i] for p in profs) / nf for i in range(m)]
    anorm = math.sqrt(sum(v * v for v in avg)) or 1.0
    coss = []
    for p in profs:
        pn = math.sqrt(sum(v * v for v in p)) or 1.0
        coss.append(sum(a * b for a, b in zip(p, avg)) / (pn * anorm))
    mean_cos = sum(coss) / nf

    mean_avg = sum(avg) / m
    top6 = sorted(avg, reverse=True)[:6]
    top6_ratio = (sum(top6) / 6.0) / max(1e-9, mean_avg)

    # 主峰值行（排除最边缘 3 行防止黑边/舞台地平线恰好落在边缘误判）
    interior = range(3, m - 3)
    pk = max(interior, key=lambda r: avg[r])
    agree = 0
    for p in profs:
        lo = max(1, pk - 3)
        hi = min(m - 1, pk + 4)
        seg_max = max(p[lo:hi])
        # 该帧峰值是否落在众数峰值附近
        f_pk = max(interior, key=lambda r: p[r])
        if abs(f_pk - pk) <= 3 and p[pk] >= 0.65 * seg_max:
            agree += 1
    agree_ratio = agree / float(nf)

    # 主峰值 ±2 行（共 5 行）上的亮笔画像素均值与帧间亮度变化（排除静态歌名/UP主水印/字幕条装饰）
    y_peak0 = max(ys_sub[0] + 2, ys_sub[pk] - 2)
    y_peak1 = min(ys_sub[-1] - 2, y_peak0 + 4)
    bp_vals = []
    diffs = []
    ref_diffs = []
    for fi in range(nf):
        off_base = fi * FB
        bsum = 0.0
        for r_i in range(pk - 2, pk + 3):
            if 0 <= r_i < nb:
                bsum += row_bright_frames[fi][r_i]
        bp_vals.append(bsum / 5.0)
        if fi > 0:
            ds = 0
            cnt = 0
            for y in range(y_peak0, y_peak1 + 1):
                o1 = (fi - 1) * FB + y * W
                o2 = fi * FB + y * W
                for x in range(40, 280, 2):
                    d = buf[o1 + x] - buf[o2 + x]
                    ds += d if d >= 0 else -d
                    cnt += 1
            diffs.append(ds / max(1, cnt))
            rds = 0
            rcnt = 0
            for y in range(ys_ref[0], ys_ref[-1], 2):
                o1 = (fi - 1) * FB + y * W
                o2 = fi * FB + y * W
                for x in range(40, 280, 2):
                    d = buf[o1 + x] - buf[o2 + x]
                    rds += d if d >= 0 else -d
                    rcnt += 1
            ref_diffs.append(rds / max(1, rcnt))
    bp_mean = sum(bp_vals) / nf
    td_peak = sum(diffs) / len(diffs) if diffs else 0.0
    td_ref = sum(ref_diffs) / len(ref_diffs) if ref_diffs else 0.0

    # 综合置信度（各分量 0~1，权重可解释）
    cos_s = max(0.0, min(1.0, (mean_cos - 0.55) / 0.40))
    agree_s = max(0.0, min(1.0, (agree_ratio - 0.30) / 0.50))
    sharp_s = max(0.0, min(1.0, (top6_ratio - 1.15) / 1.10))
    stroke_s = max(0.0, min(1.0, (bp_mean - 5.0) / 25.0))
    change_s = max(0.0, min(1.0, (td_peak - 4.0) / 16.0))
    conf = round(0.25 * cos_s + 0.20 * agree_s + 0.20 * sharp_s + 0.15 * stroke_s + 0.20 * change_s, 3)
    conf = max(0.0, min(1.0, conf))

    has = bool(bp_mean >= 6.0 and mean_cos >= 0.68 and agree_ratio >= 0.40
               and td_peak >= 6.5 and change_s >= 0.15 and conf >= 0.50)
    if has:
        reason = ('画面下方字幕带确认硬字幕：%d/%d 帧峰值行一致（行投影相似度 %.2f），'
                  '行锐度 %.2f，峰区亮笔画 %.1f px，换词动态 %.1f' % (agree, nf, mean_cos, top6_ratio, bp_mean, td_peak))
    else:
        reason = ('底部字幕带未确认歌词（峰值一致 %d/%d、相似度 %.2f、行锐度 %.2f、峰区亮笔画 %.1fpx、'
                  '帧间变化 %.1f；可能无内嵌字幕或字幕不在底部带）' % (agree, nf, mean_cos, top6_ratio, bp_mean, td_peak))
    return has, conf, reason


class _RgbFrameView(object):
    """轻量 RGB 帧包装（无 PIL 环境下供 analyze_pil_frames 使用 numpy 数据）。"""
    __slots__ = ('_a', 'size')

    def __init__(self, arr, w, h):
        self._a = arr
        self.size = (int(w), int(h))

    def convert(self, mode):
        return self

    def resize(self, size):
        np = hardsub_region_np()
        if np is None or size == self.size:
            return self
        tw, th = int(size[0]), int(size[1])
        yi = (np.arange(th) * (self._a.shape[0] / float(th))).astype(int)
        xi = (np.arange(tw) * (self._a.shape[1] / float(tw))).astype(int)
        return _RgbFrameView(self._a[yi][:, xi], tw, th)

    def __array__(self, dtype=None, copy=None):
        import numpy as np
        return np.asarray(self._a, dtype=dtype or np.uint8)


def hardsub_region_np():
    try:
        import hardsub_region as _hr
        return _hr._get_numpy()
    except Exception:
        return None


_VIS_HS_CACHE = os.path.join(_curated_dir(), 'hardsub_screen_vis_cache.json')
_ZONE_CN = {
    'bottom': '底部', 'top': '顶部', 'top_left': '左上角', 'top_right': '右上角',
    'middle': '画面中上部/中部', 'bottom_left': '左下角', 'bottom_right': '右下角',
}


def _vis_cache_read():
    d = _read_json(_VIS_HS_CACHE, {}) or {}
    return d if isinstance(d, dict) else {}


def _vis_cache_write(ent_key, val):
    try:
        cur = _vis_cache_read()
        cur[ent_key] = val
        if len(cur) > 2400:
            ordered = sorted(cur.items(), key=lambda kv: float((kv[1] or {}).get('ts') or 0))
            keep = dict(ordered[-2000:])
            cur = keep
        _write_json_atomic(_VIS_HS_CACHE, cur)
    except Exception:
        pass


def _resolve_hs_item(bvid_or_item):
    """解析硬字幕检测条目元信息（cid/duration 等）。"""
    if isinstance(bvid_or_item, dict):
        it = dict(bvid_or_item)
    else:
        bv0 = str(bvid_or_item or '').strip()
        it = None
        with _ORIG_META_LOCK:
            m = dict(_ORIG_META.get(bv0) or {})
        if m.get('cid'):
            it = {'bvid': bv0, 'key': bv0, 'cid': m.get('cid'), 'page': m.get('page') or 1,
                  'duration': m.get('duration') or 0}
        else:
            for x in get_wall_playlist():
                if x.get('bvid') == bv0:
                    it = dict(x)
                    break
        if it is None:
            try:
                import app
                it = app.item_from_bvid(bv0)
            except Exception:
                it = None
        if not it:
            return None
    bv = str(it.get('bvid') or '').strip()
    if not bv:
        return None
    _remember_meta(it)
    return it


def _fetch_one_rgb_frame(ff, src, ts, is_local, W, H):
    """单时间点快速 seek 抽 1 帧 RGB24（网络流 -ss 在 -i 前只拉关键帧 GOP 片段）。"""
    cmd = [ff, '-nostdin', '-hide_banner', '-loglevel', 'error', '-ss', '%.2f' % float(ts)]
    if not is_local:
        import app
        cmd += ['-user_agent', app.UA,
                '-headers', 'Referer: https://www.bilibili.com\r\nOrigin: https://www.bilibili.com\r\n']
    cmd += ['-i', src, '-frames:v', '1', '-vf', 'scale=%d:%d' % (W, H),
            '-an', '-sn', '-dn', '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1']
    try:
        pr = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=14, creationflags=NO_WIN)
        raw = pr.stdout or b''
        if len(raw) >= W * H * 3:
            return raw[:W * H * 3]
    except Exception:
        pass
    return None


def detect_hardsub_full(bvid_or_item, sample_count=7, use_cache=True):
    """全画面（左上/右上/中部/底部/左下/右下等 7 区域）检测视频是否自带内嵌硬字幕（纯 CPU，零 OCR，零 GPU）。

    返回 dict：{ok, has, conf, zone, box, reason}。结果按曲目 key 缓存到本地 JSON。
    """
    sample_count = max(4, min(10, int(sample_count or 7)))
    try:
        import hardsub_region
        if hardsub_region._get_numpy() is None:
            return {'ok': False, 'has': False, 'conf': 0.0, 'zone': None, 'box': None, 'reason': 'numpy 不可用'}
    except Exception as e:
        return {'ok': False, 'has': False, 'conf': 0.0, 'zone': None, 'box': None, 'reason': 'hardsub_region 不可用：%s' % str(e)[:60]}

    it = _resolve_hs_item(bvid_or_item)
    if not it:
        return {'ok': False, 'has': False, 'conf': 0.0, 'zone': None, 'box': None, 'reason': '未找到该视频的元信息'}
    key = _canon_key(it)
    ck = 'vis_v1:' + key
    if use_cache:
        ent = _vis_cache_read().get(ck)
        if isinstance(ent, dict) and isinstance(ent.get('has'), bool) and time.time() - float(ent.get('ts') or 0) < 30 * 86400:
            return ent

    # 本地已缓存视频：直接复用全画面检测器（含磁盘结果缓存与三级抽帧）
    local_vp = None
    try:
        import cache_media
        local_vp = cache_media.local_video_path(key, allow_downloads=False)
    except Exception:
        local_vp = None
    dur = float(it.get('duration') or 0)
    if local_vp:
        try:
            import hardsub_region
            r = hardsub_region.detect_subtitle_region(local_vp, duration=(dur if dur > 5 else None),
                                                      samples=max(6, sample_count), timeout_sec=18)
            has = bool(r.get('has_subtitle'))
            conf = float(r.get('confidence') or 0.0)
            zone = r.get('zone')
            reason = r.get('msg') or ('全画面检测确认硬字幕' if has else '全画面未确认持续硬字幕')
            out = {'ok': bool(r.get('ok', True)), 'has': has, 'conf': round(conf, 3),
                   'zone': zone, 'box': r.get('box'), 'reason': reason, 'ts': time.time()}
            if out['ok']:
                _vis_cache_write(ck, out)
            return out
        except Exception as e:
            return {'ok': False, 'has': False, 'conf': 0.0, 'zone': None, 'box': None, 'reason': '本地全画面检测异常：%s' % str(e)[:80]}

    # 网络流：低清画面流（qn=32）全片多时间点抽彩色 RGB 帧（白字/黄字+深色描边色彩特征需 RGB）
    url = None
    try:
        import app
        vp = app.fetch_video(_play_item_for(it), qn=32)
        urls = (vp or {}).get('urls') or []
        if urls:
            url = urls[0]
    except Exception as e:
        return {'ok': False, 'has': False, 'conf': 0.0, 'zone': None, 'box': None, 'reason': '获取低清视频流失败：%s' % str(e)[:80]}
    if not url:
        return {'ok': False, 'has': False, 'conf': 0.0, 'zone': None, 'box': None, 'reason': '没有可用视频流地址'}

    try:
        import karaoke
        ff = karaoke.find_ffmpeg()
    except Exception:
        ff = None
    if not ff:
        return {'ok': False, 'has': False, 'conf': 0.0, 'zone': None, 'box': None, 'reason': '未找到 ffmpeg'}

    # 时间点覆盖全片 6%~86%（避开片头封面大字，兼顾中上部与上下不同区段的歌词）
    W, H = 480, 270
    if dur > 45:
        t_lo = max(5.0, dur * 0.06)
        t_hi = max(t_lo + (sample_count - 1) * 2.0, min(dur - 5.0, dur * 0.86))
    else:
        t_lo = 2.0
        t_hi = max(8.0, min(25.0, dur - 2.0 if dur > 12 else max(4.0, dur - 1.0)))
    ts_list = [t_lo + (t_hi - t_lo) * (i + 0.5) / float(sample_count) for i in range(sample_count)]

    raw_frames = []
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix='hs-vis') as ex:
            for res in ex.map(lambda t: _fetch_one_rgb_frame(ff, url, t, False, W, H), ts_list):
                if res:
                    raw_frames.append(res)
    except Exception as e:
        return {'ok': False, 'has': False, 'conf': 0.0, 'zone': None, 'box': None, 'reason': '并行抽帧异常：%s' % str(e)[:80]}

    if len(raw_frames) < 3:
        return {'ok': False, 'has': False, 'conf': 0.0, 'zone': None, 'box': None, 'reason': '网络流有效抽帧不足（仅 %d 帧）' % len(raw_frames)}

    try:
        np_mod = hardsub_region_np()
        arr_list = [np_mod.frombuffer(b, dtype=np_mod.uint8).reshape((H, W, 3)).copy() for b in raw_frames]
        views = [_RgbFrameView(a, W, H) for a in arr_list]
        import hardsub_region
        r = hardsub_region.analyze_pil_frames(views)
        has = bool(r.get('has_subtitle'))
        conf = float(r.get('confidence') or 0.0)
        zone = r.get('zone')
        zcn = _ZONE_CN.get(zone, zone or '')
        msg = r.get('msg') or ''
        reason = ('全画面检出持续硬字幕（位置：%s，置信 %.2f）' % (zcn, conf)) if has else ('全画面未确认持续硬字幕（%s）' % msg[:80])
        out = {'ok': True, 'has': has, 'conf': round(conf, 3), 'zone': zone, 'box': r.get('box'),
               'reason': reason, 'ts': time.time()}
        _vis_cache_write(ck, out)
        return out
    except Exception as e:
        return {'ok': False, 'has': False, 'conf': 0.0, 'zone': None, 'box': None, 'reason': '全画面像素分析异常：%s' % str(e)[:80]}


def detect_hardsub_frames(bvid_or_item, sample_count=6):
    """兼容旧签名 (has, conf, reason)：内部已升级为全画面多区域彩色检测。"""
    d = detect_hardsub_full(bvid_or_item, sample_count=max(6, int(sample_count or 6)))
    return bool(d.get('has')), float(d.get('conf') or 0.0), str(d.get('reason') or '')


# ---------------------------------------------------------------------------
# 任务三：本地音频资产预产（只拉音频流存 m4a 或复用已有文件，绝不下载视频）
# ---------------------------------------------------------------------------
def _good_audio_file(path, min_bytes=20000):
    try:
        return bool(path and os.path.isfile(path) and os.path.getsize(path) > min_bytes)
    except Exception:
        return False


def _download_audio_to_m4a(play_item, out_path, aq=30216, timeout=100):
    """通过 app.fetch_playurl 只取音频流 URL，再用 ffmpeg -vn 转成 m4a 存盘。绝不下载视频流。"""
    import app
    import karaoke
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    pl = app.fetch_playurl(play_item, aq=aq)
    urls = (pl or {}).get('urls') or []
    if not urls:
        return False
    ff = karaoke.find_ffmpeg()
    tmp = out_path + '.part.%d.m4a' % os.getpid()
    if os.path.exists(tmp):
        try:
            os.remove(tmp)
        except Exception:
            pass
    ok = False
    for url in urls[:2]:
        for acodec_args in (['-c:a', 'copy'], ['-c:a', 'aac', '-b:a', '192k']):
            try:
                cmd = [
                    ff, '-y', '-nostdin', '-hide_banner', '-loglevel', 'error',
                    '-user_agent', app.UA,
                    '-headers', 'Referer: https://www.bilibili.com/\r\nOrigin: https://www.bilibili.com/\r\n',
                    '-i', url, '-t', '900', '-vn', '-sn', '-dn',
                ] + acodec_args + ['-movflags', '+faststart', tmp]
                pr = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, timeout=timeout, creationflags=NO_WIN)
                if pr.returncode == 0 and _good_audio_file(tmp):
                    os.replace(tmp, out_path)
                    ok = True
                    break
            except Exception:
                pass
            finally:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except Exception:
                        pass
        if ok:
            break
    return ok and _good_audio_file(out_path)


def _find_local_strip_files(bv, key):
    """按优先级查本地已生成好的消音伴奏文件（AI 消音、v3、v2、v1），直接复用原路径不复制。"""
    import karaoke
    kdir = getattr(karaoke, 'KDIR', None) or paths.dir('karaoke')
    keys_to_try = []
    for kk in (bv, key):
        if kk and kk not in keys_to_try:
            keys_to_try.append(kk)
    for kk in keys_to_try:
        sk = re.sub(r'[^0-9A-Za-z_.-]', '_', str(kk))
        cands = [
            (os.path.join(kdir, 'inst_ai_%s.m4a' % sk), 'ai_local_cache'),
            (os.path.join(kdir, 'inst_v3_%s.m4a' % sk), 'v3_local_cache'),
            (os.path.join(kdir, 'inst_v2_%s.m4a' % sk), 'v2_local_cache'),
            (os.path.join(kdir, 'inst_%s.m4a' % sk), 'v1_local_cache'),
        ]
        for p, kind in cands:
            if _good_audio_file(p):
                return os.path.abspath(p), kind
    return '', ''


def _cached_match_bv(bv, key):
    import karaoke
    mdir = getattr(karaoke, 'MATCH_DIR', None) or os.path.join(paths.dir('karaoke'), 'match')
    for kk in (key, bv):
        if not kk:
            continue
        sk = re.sub(r'[^0-9A-Za-z_.-]', '_', str(kk))
        p = os.path.join(mdir, sk + '.json')
        d = _read_json(p, None)
        if isinstance(d, dict):
            abv = str(d.get('bvid') or d.get('key') or '').strip()
            if abv.startswith('BV') and not d.get('failed'):
                return abv
    return ''


def _prepare_orig_audio(it, key, bv, allow_download=True):
    import cache_media
    # 1) 专用资产目录已有原唱 m4a 直接复用
    adir = _assets_dir()
    out_p = os.path.join(adir, 'orig_%s.m4a' % _safe_key(key))
    if _good_audio_file(out_p):
        return os.path.abspath(out_p), 'local_asset_cache'
    # 2) 复用 media_cache 已有的自动缓存音频（0 网络）：
    # 用 NTFS 硬链接（跨盘兜底复制）放到持久 K 歌资产目录，避免 media_cache LRU 清理后 K 歌原唱路径失效
    for kk in (key, bv):
        p = cache_media.local_audio_path(kk)
        if _good_audio_file(p):
            try:
                os.makedirs(adir, exist_ok=True)
                if not os.path.exists(out_p):
                    try:
                        os.link(p, out_p)
                    except Exception:
                        import shutil as _sh
                        _sh.copy2(p, out_p)
                if _good_audio_file(out_p):
                    try:
                        cache_media.register_media_file(os.path.abspath(out_p), key, it.get('title') or key,
                                                       kind='audio', source_type='download')
                    except Exception:
                        pass
                    return os.path.abspath(out_p), 'media_cache'
            except Exception:
                pass
            return os.path.abspath(p), 'media_cache'
    # 3) 拉纯音频流转 m4a（不下视频画面）
    if allow_download and bv:
        pit = _play_item_for(it)
        if _download_audio_to_m4a(pit, out_p, aq=30216):
            try:
                cache_media.register_media_file(os.path.abspath(out_p), key, it.get('title') or key,
                                               kind='audio', source_type='download')
            except Exception:
                pass
            return os.path.abspath(out_p), 'download_audio_only'
    return '', ''


def _prepare_accomp_audio(it, key, bv, allow_download=True, allow_v3_strip=True):
    import cache_media
    import karaoke
    # 1) 本地已生成的消音伴奏文件（AI/v3/v2/v1 缓存直接复用，0 网络 0 算力）
    p, kind = _find_local_strip_files(bv, key)
    if p:
        return p, kind

    # 2) 本地已匹配过的 B 站原版伴奏 BV：先看其音频是否已在 media_cache 缓存
    abv_cached = _cached_match_bv(bv, key)
    if abv_cached:
        for kk in (abv_cached,):
            lp = cache_media.local_audio_path(kk)
            if _good_audio_file(lp):
                return os.path.abspath(lp), 'bili_official_cached'
        try:
            lm = cache_media.lookup_local_media(abv_cached, 'audio', allow_downloads=False)
            if _good_audio_file(lm):
                return os.path.abspath(lm), 'bili_official_cached'
        except Exception:
            pass

    out_p = os.path.join(_assets_dir(), 'acc_%s.m4a' % _safe_key(key))
    if _good_audio_file(out_p):
        # 之前预产落盘的官方原版伴奏音频直接复用（保留真实来源标签）
        prev_k = str(it.get('accomp_kind') or '')
        if prev_k in ('bili_official_audio', 'bili_official_cached', 'ai_local_cache', 'v3_local_cache', 'v3_local_generated'):
            return os.path.abspath(out_p), prev_k
        return os.path.abspath(out_p), 'bili_official_audio'

    # 3) 从 B 站找原版伴奏并只拉其音频流转 m4a（仅音频，几 MB）
    if allow_download:
        abvs = []
        if abv_cached:
            abvs.append(abv_cached)
        try:
            sr = karaoke.find_accomp(_play_item_for(it))
            for r in (sr or {}).get('results') or []:
                rb = str(r.get('bvid') or '').strip()
                if rb.startswith('BV') and rb not in abvs and r.get('hit') and not r.get('bad'):
                    abvs.append(rb)
            if len(abvs) < 3:
                for r in (sr or {}).get('results') or []:
                    rb = str(r.get('bvid') or '').strip()
                    if rb.startswith('BV') and rb not in abvs and not r.get('bad'):
                        abvs.append(rb)
        except Exception:
            pass
        for ab in abvs[:2]:
            try:
                apit = {'bvid': ab, 'title': it.get('title') or ab}
                if _download_audio_to_m4a(apit, out_p, aq=30216):
                    # 登记在伴奏自身的 BV 名下，绝不登记到原唱 key 名下以免污染原唱缓存查找
                    try:
                        cache_media.register_media_file(os.path.abspath(out_p), ab,
                                                       (it.get('title') or '') + '（伴奏）',
                                                       kind='audio', source_type='download')
                    except Exception:
                        pass
                    # 记录匹配缓存，下次直接命中本地文件或已知 BV
                    try:
                        mdir = getattr(karaoke, 'MATCH_DIR', None) or os.path.join(paths.dir('karaoke'), 'match')
                        os.makedirs(mdir, exist_ok=True)
                        _write_json_atomic(os.path.join(mdir, _safe_key(bv) + '.json'),
                                           {'bvid': ab, 'key': bv, 'ts': time.time(), 'via': 'play_modes'})
                    except Exception:
                        pass
                    return os.path.abspath(out_p), 'bili_official_audio'
            except Exception:
                continue

    # 4) 最后兜底：本地 v3 ffmpeg CPU 消音（M/S 分频相消，纯 CPU 不占 GPU），一次生成永久存盘
    if allow_v3_strip and bv:
        try:
            pit = _play_item_for(it)
            pit['key'] = bv   # karaoke.strip_vocals 要求纯 BV key
            res = karaoke.strip_vocals(pit)
            if res and res.get('ok'):
                vp3 = karaoke.inst_path(bv)
                if _good_audio_file(vp3):
                    return os.path.abspath(vp3), ('v3_local_cache' if res.get('cached') else 'v3_local_generated')
        except Exception:
            pass
    return '', 'none'


def prepare_kara_assets(it, offset_sec=DEFAULT_OFFSET_SEC, allow_download=True, allow_v3_strip=True):
    """为单首 K 歌候选预产/复用本地原唱与伴奏音频文件，返回持久化 item 结构。"""
    bv = str(it.get('bvid') or '').strip()
    key = it.get('key') or bv
    title = it.get('title') or ''
    upper = it.get('upper') or ''
    try:
        dur = int(round(music_detect.parse_sec(it.get('duration'))))
    except Exception:
        dur = 0
    cover = str(it.get('cover') or '')
    if cover.startswith('//'):
        cover = 'https:' + cover

    orig_p, orig_src = _prepare_orig_audio(it, key, bv, allow_download=allow_download)
    acc_p, acc_kind = '', 'none'
    # 只要原唱音频可用（本地缓存或已拉取成功），即可继续本地消音兜底伴奏
    orig_ok = _good_audio_file(orig_p)
    acc_allow_v3 = bool(allow_v3_strip and (orig_ok or allow_download))
    acc_p, acc_kind = _prepare_accomp_audio(it, key, bv, allow_download=allow_download,
                                            allow_v3_strip=acc_allow_v3)
    ready = bool(_good_audio_file(orig_p) and _good_audio_file(acc_p))

    hs_conf = bool(it.get('hard_subs_confirmed'))
    hs_note = it.get('hard_sub_note') or ('画面抽帧确认自带硬字幕' if hs_conf else '标题标注字幕')
    reason = str(it.get('reason') or '')
    extra_r = '画面硬字幕' if hs_conf else '内嵌字幕'
    if extra_r not in reason:
        reason = (reason + '·' if reason else '') + extra_r

    return {
        'key': key,
        'bvid': bv,
        'title': title,
        'upper': upper,
        'duration': dur,
        'cover': cover,
        'hard_subs': True,
        'hard_subs_confirmed': hs_conf,
        'hard_sub_confidence': it.get('hard_sub_confidence'),
        'hard_sub_note': hs_note,
        'delay_offset_sec': float(offset_sec),
        'orig_audio_path': os.path.abspath(orig_p) if orig_p else '',
        'accomp_audio_path': os.path.abspath(acc_p) if acc_p else '',
        'accomp_kind': acc_kind or 'none',
        'orig_source': orig_src or '',
        'assets_ready': bool(ready),
        'reason': reason,
    }


def generate_karaoke_playlist(kara_target=12, wall_items=None, max_visual_checks=12,
                              delay_offset_sec=DEFAULT_OFFSET_SEC, prepare_assets=True,
                              allow_download=True, allow_v3_strip=True, progress_cb=None, save=True):
    """精选画面带字幕的纯歌曲生成免字幕 K 歌歌单，并预产/登记本地原唱与伴奏音频路径。

    hard_subs_confirmed=True 表示通过全画面多区域字幕像素分析确认（左上/右上/中部/底部均算）；为补足目标首数时，
    允许补入标题明确标注字幕且通过严格歌曲过滤的曲目，此时 hard_subs_confirmed=False 如实标注。
    """
    kara_target = max(1, int(kara_target or 12))
    offset_sec = float(delay_offset_sec if delay_offset_sec is not None else DEFAULT_OFFSET_SEC)

    if progress_cb:
        progress_cb('正在汇总候选与喜好权重', 26, '')

    # 汇总候选来源：屏保歌单高分项 + 本地库明确带字幕的纯歌曲 MV/翻唱/LIVE
    pool_map = {}
    w_items = list(wall_items) if wall_items is not None else get_wall_playlist()

    pctx = _build_preference_context()

    def _score_for_kara(it):
        sc = _score_candidate(it, pctx)
        sc['reason'] = it.get('reason') or sc['reason']
        return sc

    # 先给屏保歌单条目算 K 歌排序分（附加本地缓存与伴奏已有情况加权，优先复用本地产物省下载）
    cand_base = []
    seen_keys = set()

    def _consider(it, title_sig=False):
        if not isinstance(it, dict):
            return
        if it.get('valid') is False:
            return
        # 非歌曲严格二次过滤（K 歌额外排除纯音乐/无人声/纯伴奏）
        if not is_song_video(it, min_dur=35, max_dur=14400, for_karaoke=True):
            return
        it = dict(it)
        bv = str(it.get('bvid') or '').strip()
        if not bv:
            return
        k = _canon_key(it)
        if k in seen_keys:
            return
        seen_keys.add(k)
        _remember_meta(it)
        title = str(it.get('title') or '')
        tag_s = _tags_text(it)
        strong_sig = bool(_STRONG_SUB_TITLE_RX.search(title + ' ' + tag_s)) or title_sig
        base_sc = it.get('reason_score') if it.get('reason_score') is not None else _score_for_kara(it)['reason_score']
        has_local_orig = bool(cache_media_local(bv) or cache_media_local(k))
        acc_p, _acc_k = _find_local_strip_files(bv, k)
        prio = float(base_sc or 50)
        if is_medley_title(title, tag_s):
            prio += 30.0
        if strong_sig:
            prio += 12.0
        if has_local_orig:
            prio += 8.0
        if acc_p:
            prio += 7.0
        it['_k_prio'] = prio
        it['_k_strong_sig'] = strong_sig
        it['_k_has_local_orig'] = has_local_orig
        it['_k_has_local_acc'] = bool(acc_p)
        cand_base.append(it)

    import cache_media as _cm_local  # noqa: F401
    for wit in w_items:
        # 屏保歌单 item 可能没有 cid，补回本地元信息
        cand = dict(wit)
        with _ORIG_META_LOCK:
            m = _ORIG_META.get(str(cand.get('key') or '')) or _ORIG_META.get(str(cand.get('bvid') or '')) or {}
        if m.get('cid') and not cand.get('cid'):
            cand['cid'] = m.get('cid')
        cand['duration'] = cand.get('duration') or m.get('duration') or 0
        _consider(cand, title_sig=bool(_SUB_SIGNAL_RX.search(str(cand.get('title') or ''))))

    for lit in (pctx['lib_items'] + pctx['prof_items']):
        title = str(lit.get('title') or '')
        if _SUB_SIGNAL_RX.search(title):
            _consider(lit, title_sig=bool(_STRONG_SUB_TITLE_RX.search(title)))

    cand_base.sort(key=lambda x: -x['_k_prio'])
    cand_base = _dedup_songs(cand_base)
    # _dedup_songs 保留字典内字段但会去掉 _nt/_nu；_k_prio 还在
    cand_base.sort(key=lambda x: -x.get('_k_prio', 0))

    # 1) 视觉确认画面自带字幕（只抽低清灰度小图，纯 CPU；限制抽样个数控制成本）
    if progress_cb:
        progress_cb('视觉确认画面自带字幕', 28, '')
    confirmed = []
    probed_keys = set()
    max_vis = max(0, int(max_visual_checks))
    vis_tried = 0
    for c in cand_base:
        if vis_tried >= max_vis or len(confirmed) >= max(kara_target * 2, 8):
            break
        # 优先视觉检测：带字幕标题信号或 MV/PV/MMD 画面候选
        vis_tried += 1
        probed_keys.add(c['key'])
        if progress_cb:
            progress_cb('正在视觉确认画面自带字幕（%d/%d）' % (vis_tried, min(max_vis, len(cand_base))),
                        28 + int(14.0 * vis_tried / max(1, min(max_vis, len(cand_base)))), c.get('title') or '')
        try:
            _hfd = detect_hardsub_full(c, sample_count=7)
            has, conf, hs_reason = bool(_hfd.get('has')), float(_hfd.get('conf') or 0.0), str(_hfd.get('reason') or '')
        except Exception as e:
            has, conf, hs_reason = False, 0.0, '视觉初筛异常：%s' % str(e)[:60]
            _hfd = {}
        c = dict(c)
        c['hard_sub_confidence'] = round(float(conf), 3)
        if _hfd.get('zone'):
            c['subtitle_zone'] = _hfd.get('zone')
        if _hfd.get('box'):
            c['subtitle_box'] = _hfd.get('box')
        if has:
            c['hard_subs_confirmed'] = True
            c['hard_subs'] = True
            c['hard_sub_note'] = hs_reason
            confirmed.append(c)
        time.sleep(0.15)

    # 按优先级构建资产预产顺序：视觉确认 > 标题强字幕信号 > 其它屏保字幕信号
    ordered = []
    seen_o = set()
    for group in (
        confirmed,
        [c for c in cand_base if c.get('_k_strong_sig') and c['key'] not in {x['key'] for x in confirmed}],
        [c for c in cand_base if c['key'] not in {x['key'] for x in confirmed} and c['key'] not in probed_keys],
    ):
        for c in group:
            if c['key'] in seen_o:
                continue
            seen_o.add(c['key'])
            cc = dict(c)
            if cc['key'] not in {x['key'] for x in confirmed}:
                cc['hard_subs_confirmed'] = False
                cc['hard_sub_note'] = ('标题明确标注内嵌/中日/硬字幕（未经画面抽帧确认）'
                                       if cc.get('_k_strong_sig') else '来自屏保歌单的歌词相关候选')
            else:
                for xc in confirmed:
                    if xc['key'] == cc['key']:
                        cc = dict(xc)
                        break
            cc['hard_subs'] = True
            ordered.append(cc)

    # 清理内部辅助字段
    out_items = []
    if prepare_assets:
        pool_limit = min(len(ordered), max(kara_target * 4, kara_target + 10))
        pool_limit = min(len(ordered), pool_limit)
        # 优先确保视觉确认曲目与原唱/伴奏已缓存曲目排在前面（已在 prio 中体现）
        i = 0
        while i < len(ordered) and len(out_items) < kara_target and i < pool_limit:
            c = ordered[i]
            i += 1
            if progress_cb:
                progress_cb('正在预产第 %d/%d 首本地原唱与伴奏音频' % (len(out_items) + 1, kara_target),
                            42 + int(53.0 * (i - 1) / max(1, pool_limit)), c.get('title') or '',
                            extra={'done_items': len(out_items), 'total_items': kara_target})
            try:
                ent = prepare_kara_assets(c, offset_sec=offset_sec, allow_download=allow_download,
                                          allow_v3_strip=allow_v3_strip)
            except Exception as e:
                try:
                    import app
                    app.log('play_modes 预产单首失败跳过:', c.get('key'), str(e)[:120])
                except Exception:
                    pass
                continue
            # 原唱与伴奏都缺失的条目跳过，继续用后面的候选补齐
            if not ent.get('orig_audio_path') and not ent.get('accomp_audio_path'):
                continue
            out_items.append(ent)
            if progress_cb:
                progress_cb('已完成 %d 首本地音频预产（K歌目标 %d 首）' % (len(out_items), kara_target),
                            42 + int(53.0 * len(out_items) / max(1, kara_target)), c.get('title') or '',
                            extra={'done_items': len(out_items), 'total_items': kara_target,
                                   'ready_count': sum(1 for x in out_items if x.get('assets_ready'))})
    else:
        for c in ordered[:kara_target]:
            cc = dict(c)
            cc.pop('_k_prio', None)
            cc.pop('_k_strong_sig', None)
            cc.pop('_k_has_local_orig', None)
            cc.pop('_k_has_local_acc', None)
            cc['delay_offset_sec'] = offset_sec
            cc.setdefault('orig_audio_path', '')
            cc.setdefault('accomp_audio_path', '')
            cc.setdefault('accomp_kind', 'none')
            cc.setdefault('assets_ready', False)
            out_items.append(cc)

    ready_cnt = sum(1 for x in out_items if x.get('assets_ready'))
    # 严格保证 K 歌歌单 ⊂ 屏保歌单（含一键精选补自本地库的条目：先追加进屏保歌单尾部，再按屏保 key 集合收敛）
    try:
        wdoc_cur = _read_json(_wall_path(), {}) or {}
        wall_list_now = list(wdoc_cur.get('items') or w_items)
        wall_keys_set = {str(x.get('key') or '') for x in wall_list_now if isinstance(x, dict)}
        wall_keys_set |= {str(x.get('bvid') or '') for x in wall_list_now if isinstance(x, dict)}
        changed_w = False
        for ent in out_items:
            ek = str(ent.get('key') or '')
            eb = str(ent.get('bvid') or '')
            if (ek and ek in wall_keys_set) or (eb and eb in wall_keys_set):
                continue
            w_ent = dict(ent)
            w_ent.pop('_k_prio', None)
            wall_list_now.append(w_ent)
            if ek: wall_keys_set.add(ek)
            if eb: wall_keys_set.add(eb)
            changed_w = True
        if changed_w:
            _write_json_atomic(_wall_path(), {
                'name': wdoc_cur.get('name') or '屏保精选歌单', 'kind': 'wallpaper',
                'updated_at': time.time(), 'count': len(wall_list_now), 'items': wall_list_now,
            })
        out_items = [ent for ent in out_items
                     if (str(ent.get('key') or '') in wall_keys_set or str(ent.get('bvid') or '') in wall_keys_set)]
    except Exception:
        pass

    doc = {
        'name': 'K歌硬字幕错时精选歌单',
        'kind': 'karaoke_hardsub',
        'updated_at': time.time(),
        'count': len(out_items),
        'default_offset_sec': offset_sec,
        'items': out_items,
    }
    if save:
        _write_json_atomic(_kara_path(), doc)
    return {
        'ok': True,
        'count': len(out_items),
        'ready_count': ready_cnt,
        'wall_count': len(w_items),
        'playlist': doc,
        'message': 'K歌硬字幕歌单精选 %d 首（%d 首本地原唱+伴奏已就绪，默认画面提前 %.1f 秒播放）' % (
            len(out_items), ready_cnt, offset_sec),
    }


def cache_media_local(key):
    try:
        import cache_media
        return cache_media.local_audio_path(key)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 一键精选后台任务（串行单线程，防重复启动）
# ---------------------------------------------------------------------------
def _job_update(**kw):
    with _BUILD_LOCK:
        _BUILD_JOB.update(kw)


def _sync_job_counts_from_disk_once():
    if _JOB_COUNTS_SYNCED[0]:
        return
    _JOB_COUNTS_SYNCED[0] = True
    try:
        with _BUILD_LOCK:
            if _BUILD_JOB['state'] == 'idle' and _BUILD_JOB['wall_count'] == 0 and _BUILD_JOB['kara_count'] == 0:
                wd = _read_json(_wall_path(), {}) or {}
                kd = _read_json(_kara_path(), {}) or {}
                _BUILD_JOB['wall_count'] = int(wd.get('count') or len(wd.get('items') or []))
                _BUILD_JOB['kara_count'] = int(kd.get('count') or len(kd.get('items') or []))
                _BUILD_JOB['ready_count'] = sum(1 for x in (kd.get('items') or []) if x.get('assets_ready'))
    except Exception:
        pass


def get_job():
    _sync_job_counts_from_disk_once()
    with _BUILD_LOCK:
        return dict(_BUILD_JOB)


def _build_worker(wall_count, kara_count):
    def cb(stage, pct, title, extra=None):
        kw = {'stage': str(stage), 'pct': max(0, min(100, int(round(pct)))), 'cur_title': str(title or '')[:80]}
        if extra:
            kw.update(extra)
        _job_update(**kw)

    try:
        _job_update(state='running', stage='正在分析收藏与历史喜好', pct=1, cur_title='', done_items=0,
                    total_items=int(wall_count), wall_count=0, kara_count=0, ready_count=0,
                    message='', started=time.time())
        wdoc = generate_wallpaper_playlist(target_count=wall_count, max_network_queries=8,
                                           progress_cb=lambda s, p, t: cb(s, min(25, p), t), save=True)
        wc = len(wdoc.get('items') or [])
        _job_update(wall_count=wc, done_items=wc)

        res = generate_karaoke_playlist(
            kara_target=kara_count, wall_items=wdoc.get('items') or [],
            max_visual_checks=min(12, max(kara_count * 2, 8)),
            delay_offset_sec=DEFAULT_OFFSET_SEC, prepare_assets=True,
            allow_download=True, allow_v3_strip=True,
            progress_cb=lambda s, p, t, extra=None: cb(s, p, t, extra=extra), save=True,
        )
        kc = int(res.get('count') or 0)
        rc = int(res.get('ready_count') or 0)
        done_n = int(wall_count) + kc
        total_n = max(done_n, int(wall_count) + kara_count)
        msg = ('屏保精选歌单已生成 %d 首（全部通过纯歌曲过滤）；免字幕 K 歌歌单精选 %d 首，'
               '其中 %d 首本地原唱与伴奏已预产就绪（默认画面提前 %.1f 秒，未来 K 歌零额外字幕开销）' % (
                   wc, kc, rc, DEFAULT_OFFSET_SEC))
        _job_update(state='done', stage='一键精选与本地音频预产全部完成', pct=100, cur_title='',
                    done_items=done_n, total_items=total_n, wall_count=wc, kara_count=kc,
                    ready_count=rc, message=msg)
        try:
            import app
            app.log('play_modes build done: wall=%d kara=%d ready=%d' % (wc, kc, rc))
        except Exception:
            pass
    except Exception as e:
        _job_update(state='error', stage='一键精选出错', pct=0, cur_title='',
                    message='一键精选失败：%s' % str(e)[:160])
        try:
            import app
            app.log('play_modes build error:', traceback.format_exc()[-400:])
        except Exception:
            pass


def start_build_job(wall_count=36, kara_count=12):
    """启动一键精选后台 daemon 线程；若已在运行返回 False，否则返回 True。"""
    try:
        wc = max(1, min(120, int(wall_count if wall_count is not None else 36)))
    except Exception:
        wc = 36
    try:
        kc = max(1, min(60, int(kara_count if kara_count is not None else 12)))
    except Exception:
        kc = 12
    with _BUILD_LOCK:
        t = _BUILD_THREAD[0]
        if _BUILD_JOB.get('state') == 'running' and t is not None and t.is_alive():
            return False
        _BUILD_JOB.update({
            'state': 'running', 'stage': '正在启动一键精选任务', 'pct': 0, 'cur_title': '',
            'done_items': 0, 'total_items': wc + kc, 'message': '',
            'wall_count': 0, 'kara_count': 0, 'ready_count': 0, 'started': time.time(),
        })
        th = threading.Thread(target=_build_worker, args=(wc, kc), daemon=True, name='playmodes-build')
        _BUILD_THREAD[0] = th
        th.start()
        return True


# ---------------------------------------------------------------------------
# 对外查询与本地音频流服务
# ---------------------------------------------------------------------------
def get_overview():
    m = get_mode()
    pol = subtitle_policy()
    wdoc = _read_json(_wall_path(), {}) or {}
    kdoc = _read_json(_kara_path(), {}) or {}
    w_items = wdoc.get('items') or []
    k_items = kdoc.get('items') or []
    w_exists = os.path.isfile(_wall_path())
    k_exists = os.path.isfile(_kara_path())
    k_off = kdoc.get('default_offset_sec')
    if k_off is None:
        k_off = DEFAULT_OFFSET_SEC
    return {
        'mode': m,
        'current': {'mode': m, 'label': MODE_META[m]['label'], 'desc': MODE_META[m]['desc']},
        'subtitle_policy': {'bg_auto_gen': bool(pol['bg_auto_gen']), 'note': pol['note']},
        'wall_playlist': {
            'exists': w_exists,
            'count': len(w_items) if w_exists else 0,
            'updated_at': wdoc.get('updated_at') or 0,
            'items': [
                {'key': x.get('key'), 'title': x.get('title'), 'duration': x.get('duration'),
                 'reason': x.get('reason')}
                for x in w_items[:8]
            ],
        },
        'kara_playlist': {
            'exists': k_exists,
            'count': len(k_items) if k_exists else 0,
            'ready_count': sum(1 for x in k_items if x.get('assets_ready')) if k_exists else 0,
            'updated_at': kdoc.get('updated_at') or 0,
            'default_offset': k_off,
            'items': [
                {'key': x.get('key'), 'title': x.get('title'), 'duration': x.get('duration'),
                 'offset': x.get('delay_offset_sec', k_off), 'accomp_kind': x.get('accomp_kind') or 'none'}
                for x in k_items[:8]
            ],
        },
        'job': get_job(),
        'kw_prefs': get_kw_prefs(),
    }


def get_playlist_payload(kind):
    """供 POST /api/playmodes/playlist 返回完整歌单并附加本地音频流 URL。"""
    k0 = str(kind or '').strip().lower()
    if k0 in ('wallpaper', 'wall', '屏保'):
        real_kind = 'wallpaper'
        path = _wall_path()
    elif k0 in ('karaoke', 'karaoke_hardsub', 'kara', 'ktv_hardsub', 'k歌'):
        real_kind = 'karaoke'
        path = _kara_path()
    else:
        return {'ok': False, 'error': '不支持的歌单类型（可选 wallpaper 或 karaoke）'}

    if not os.path.isfile(path):
        return {'ok': False, 'error': '歌单还没生成，请先点「一键精选生成」'}
    doc = _read_json(path, None)
    if not isinstance(doc, dict) or not isinstance(doc.get('items'), list):
        return {'ok': False, 'error': '歌单文件读取失败，请重新生成'}

    items = []
    for it in doc.get('items') or []:
        if not isinstance(it, dict):
            continue
        ent = dict(it)
        qk = urllib.parse.quote(str(it.get('key') or ''), safe='')
        orig_url = '/api/playmodes/audio/%s/orig' % qk if it.get('key') else ''
        has_acc = bool(it.get('accomp_audio_path')) or (real_kind == 'wallpaper' and bool(it.get('key')))
        acc_url = ('/api/playmodes/audio/%s/acc' % qk) if has_acc else ''
        ent['orig_audio_url'] = orig_url
        ent['accomp_audio_url'] = acc_url
        ent['acc_audio_url'] = acc_url
        if real_kind == 'karaoke':
            ent.setdefault('delay_offset_sec', doc.get('default_offset_sec') or DEFAULT_OFFSET_SEC)
            ent['offset'] = ent.get('delay_offset_sec')
        items.append(ent)
    res = {
        'ok': True,
        'kind': kind if kind in ('wallpaper', 'karaoke') else real_kind,
        'items': items,
        'count': len(items),
        'default_offset': doc.get('default_offset_sec') or DEFAULT_OFFSET_SEC,
        'updated_at': doc.get('updated_at') or 0,
    }
    return res


def resolve_registered_audio(key, which):
    """防路径穿越：只允许读取持久化歌单 JSON 里已登记过的音频路径。"""
    key_s = str(key or '').strip()
    if not key_s:
        return None
    # 先查 K 歌歌单（其本地音频路径最全），再查屏保歌单兜底
    candidates = []
    kd = _read_json(_kara_path(), {}) or {}
    for x in kd.get('items') or []:
        if isinstance(x, dict) and str(x.get('key')) == key_s:
            candidates.append(x)
            break
    wd = _read_json(_wall_path(), {}) or {}
    for x in wd.get('items') or []:
        if isinstance(x, dict) and str(x.get('key')) == key_s:
            candidates.append(x)
            break
    field = 'orig_audio_path' if which == 'orig' else 'accomp_audio_path'
    for ent in candidates:
        p = ent.get(field)
        if p and isinstance(p, str) and os.path.isfile(p):
            return os.path.abspath(p)
    return None


def serve_audio(handler, key, which, head_only=False):
    """供 app.py GET/HEAD 共用的本地音频发送（支持 Range 206）。"""
    import cache_media
    p = resolve_registered_audio(key, which)
    if not p or not os.path.isfile(p):
        body = json.dumps({'ok': False, 'error': '本地音频文件尚未预产'}, ensure_ascii=False).encode('utf-8')
        try:
            handler.send_response(404)
            handler.send_header('Content-Type', 'application/json; charset=utf-8')
            handler.send_header('Content-Length', str(len(body)))
            handler.send_header('Cache-Control', 'no-store')
            handler.end_headers()
            if not head_only:
                handler.wfile.write(body)
        except Exception:
            pass
        return
    cache_media.serve_local(handler, p, head_only=bool(head_only), content_type='audio/mp4')


# ---------------------------------------------------------------------------
# 播放范围内的「K歌歌单 / 屏保歌单」：生成来源范围配置与本地歌单式增删改查（供 /api/playmodes/* 调用）
# ---------------------------------------------------------------------------
_SOURCES_FILE = 'gen_sources_cfg.json'
DEFAULT_SOURCES = {
    'history': True,     # 以往的播放记录
    'like': True,        # 点赞
    'fav': True,         # 收藏
    'coin': True,        # 投币
    'triple': True,      # 一键三连（点赞+投币/收藏）
    'watchlater': True,  # 稍后再看
    'recommend': True,   # 根据播放习惯喜好联想推荐
}


def _sources_cfg_path():
    return os.path.join(os.path.dirname(_wall_path()), _SOURCES_FILE)


def get_sources_cfg():
    d = dict(DEFAULT_SOURCES)
    try:
        raw = _read_json(_sources_cfg_path(), {}) or {}
        for k in DEFAULT_SOURCES:
            if k in raw:
                d[k] = bool(raw[k])
    except Exception:
        pass
    return d


def set_sources_cfg(patch):
    if not isinstance(patch, dict):
        patch = patch.get('sources') if isinstance(patch, dict) else None
    d = get_sources_cfg()
    if isinstance(patch, dict):
        for k in DEFAULT_SOURCES:
            if k in patch:
                d[k] = bool(patch[k])
    try:
        _write_json_atomic(_sources_cfg_path(), d)
    except Exception:
        pass
    return d


def _source_bv_sets(pctx):
    sets = {
        'history': set(pctx['play_map'].keys()),
        'like': set(pctx['like_set'] or set()),
        'fav': set(pctx['fav_bvs'] or set()),
        'coin': set(pctx['coin_bvs'] or set()),
        'watchlater': set(pctx['watch_bvs'] or set()),
    }
    sets['triple'] = set(sets['like']) & (set(sets['coin']) | set(sets['fav']))
    # 也把 interactions.json 中显式三连动作并入 triple
    try:
        import glob as _glob
        for fp in _glob.glob(os.path.join(paths.root_dir(), 'profiles', '*', 'interactions.json')):
            j = _read_json(fp, {}) or {}
            for it in (j.get('items') or []):
                if str(it.get('action') or '').lower() in ('triple', 'like_all', 'coin_like'):
                    b = str(it.get('bvid') or it.get('key') or '')
                    if b:
                        sets['triple'].add(b)
    except Exception:
        pass
    return sets


def _apply_sources_filter(scored, pctx):
    """按用户勾选的生成来源范围过滤/加权候选。
    - 勾选了某些行为来源：属于勾选来源的优先；未勾选来源独有而勾选来源都不含的候选，若 recommend=False 剔除，若 recommend=True 仅作联想补充排在后面。
    - 行为来源一个都没勾：仅当 recommend=True 时允许按喜好联想从全库推荐，否则为空。
    """
    cfg = get_sources_cfg()
    sets = _source_bv_sets(pctx)
    beh_keys = ['history', 'like', 'fav', 'coin', 'triple', 'watchlater']
    sel_keys = [k for k in beh_keys if cfg.get(k)]
    sel_union = set()
    for k in sel_keys:
        sel_union |= sets.get(k, set())
    rec_on = bool(cfg.get('recommend'))
    if not sel_keys:
        return scored if rec_on else []

    kept = []
    for it in scored:
        bv = str(it.get('bvid') or '')
        key = str(it.get('key') or bv)
        in_sel = (bv in sel_union) or (key in sel_union)
        if in_sel:
            it['reason_score'] = round(min(170.0, float(it.get('reason_score') or 0) + 20.0), 2)
            kept.append(it)
        elif rec_on:
            # 喜好联想补充候选：不加分，排在勾选来源后面
            kept.append(it)
        # 不在勾选来源里且未开联想：剔除
    kept.sort(key=lambda x: (-float(x.get('reason_score') or 0), -int(x.get('_play_cnt') or 0)))
    return kept


def _clean_item_for_pl(it):
    import re as _re
    bv = str(it.get('bvid') or '').strip()
    k = str(it.get('key') or bv).strip()
    m = _re.search(r'BV[0-9A-Za-z]{10}', k)
    if m and not bv:
        bv = m.group(0)
    if not k and bv:
        k = bv
    if not bv and k.startswith('BV'):
        bv = k
    title = _re.sub(r'<[^>]+>', '', str(it.get('title') or it.get('name') or '')).strip()
    title = title.replace('&amp;', '&').replace('&quot;', '"').replace('&#39;', "'")
    upper = str(it.get('upper') or it.get('author') or it.get('uname') or '').strip()
    dur = music_detect.parse_sec(it.get('duration') if it.get('duration') is not None else it.get('dur'))
    dur = int(round(dur or 0))
    cover = str(it.get('cover') or it.get('pic') or '').strip()
    if cover.startswith('//'):
        cover = 'https:' + cover
    return {'key': k or bv, 'bvid': bv or k, 'title': title, 'upper': upper, 'duration': dur, 'cover': cover}


def _attach_audio_urls(kind, items):
    out = []
    for x in (items or []):
        d = dict(x)
        kk = urllib.parse.quote(str(d.get('key') or d.get('bvid') or ''), safe='')
        d['orig_audio_url'] = '/api/playmodes/audio/%s/orig' % kk
        acc_p = d.get('accomp_audio_path') or ''
        d['accomp_audio_url'] = ('/api/playmodes/audio/%s/acc' % kk) if (kind == 'karaoke' and acc_p and os.path.isfile(acc_p)) else ''
        out.append(d)
    return out


def playlist_as_result(kind):
    doc = _read_json(_kara_path() if kind == 'karaoke' else _wall_path(), {}) or {}
    items = doc.get('items') or []
    return {'ok': True, 'kind': kind, 'count': len(items), 'items': _attach_audio_urls(kind, items),
            'kw_prefs': get_kw_prefs()}


def _kara_sort_meta(it, pctx=None):
    """计算 K 歌候选等级与同级排序分（优先歌词证据，串烧与高分在同级内优先）。"""
    hinfo = _lyric_hint_info(it)
    hl = hinfo['hint_level']
    if hl == 'confirmed':
        level, tier = 'confirmed', 4
    elif hl == 'lyrics':
        level, tier = 'lyrics', 3
    elif hl == 'mv':
        level, tier = 'mv', 2
    else:
        level, tier = 'fallback', 1
    try:
        base_f = float(it.get('reason_score')) if it.get('reason_score') is not None else None
    except Exception:
        base_f = None
    if base_f is None and pctx is not None:
        try:
            base_f = float(_score_candidate(it, pctx).get('reason_score') or 50.0)
        except Exception:
            base_f = 50.0
    if base_f is None:
        base_f = 50.0
    tag_s = _tags_text(it) + ' ' + str(it.get('tags_summary') or '')
    prio = base_f + (14.0 if is_medley_title(it.get('title') or '', tag_s) else 0.0)
    return level, tier, bool(hinfo['has_hardsub_hint']), prio


def _dup_k_item(it, chosen):
    """避免 K 歌列表混入同 key / 同 BV 或高度近似版本。"""
    k = str(it.get('key') or it.get('bvid') or '')
    bv = str(it.get('bvid') or '')
    nt = _norm_song_title(it.get('title') or '')
    nu = _norm_upper(it.get('upper') or '')
    try:
        dur = float(music_detect.parse_sec(it.get('duration')) or 0)
    except Exception:
        dur = 0.0
    for old in chosen:
        ok = str(old.get('key') or old.get('bvid') or '')
        obv = str(old.get('bvid') or '')
        if (k and k == ok) or (bv and bv == obv):
            return True
        ont = _norm_song_title(old.get('title') or '')
        if nt and len(nt) >= 2 and nt == ont:
            onu = _norm_upper(old.get('upper') or '')
            try:
                odur = float(music_detect.parse_sec(old.get('duration')) or 0)
            except Exception:
                odur = 0.0
            if (nu and nu == onu) or abs(dur - odur) <= 3.5:
                return True
    return False


def _kara_regen_entry(it, wall_key, old_ent=None):
    """规范化单个 K 歌条目：保留本地音频/自定义偏移，标注歌词提示与 kara_candidate 等级。"""
    src = dict(it)
    if old_ent:
        if old_ent.get('hard_subs_confirmed'):
            src['hard_subs_confirmed'] = True
            src['hard_sub_confidence'] = old_ent.get('hard_sub_confidence')
            src['hard_sub_note'] = old_ent.get('hard_sub_note') or src.get('hard_sub_note')
    level, tier, has_hint, _prio = _kara_sort_meta(src)
    ent = dict(src)
    if old_ent:
        for fk in ('orig_audio_path', 'accomp_audio_path', 'accomp_kind', 'orig_source', 'delay_offset_sec', 'assets_ready'):
            if fk in old_ent:
                ent[fk] = old_ent[fk]
    ent['key'] = str(wall_key or src.get('key') or src.get('bvid') or '')
    ent['bvid'] = str(src.get('bvid') or ent['key'].split('#')[0])
    try:
        ent['duration'] = int(round(music_detect.parse_sec(src.get('duration')) or 0))
    except Exception:
        ent['duration'] = int(src.get('duration') or 0)
    try:
        off = float(ent.get('delay_offset_sec')) if ent.get('delay_offset_sec') is not None else float(DEFAULT_OFFSET_SEC)
    except Exception:
        off = float(DEFAULT_OFFSET_SEC)
    ent['delay_offset_sec'] = off
    if not ent.get('orig_audio_path'):
        lp = cache_media_local(ent['bvid']) or cache_media_local(ent['key'])
        if lp:
            ent['orig_audio_path'] = lp
    ent['orig_audio_path'] = str(ent.get('orig_audio_path') or '')
    ent['accomp_audio_path'] = str(ent.get('accomp_audio_path') or '')
    ent['accomp_kind'] = str(ent.get('accomp_kind') or 'none')
    ent['assets_ready'] = bool(ent.get('assets_ready')) if old_ent else False
    ent['has_hardsub_hint'] = bool(has_hint)
    ent['kara_candidate'] = True
    ent['kara_candidate_level'] = level
    ent['kara_candidate_tier'] = tier
    ent['hard_subs'] = bool(level in ('confirmed', 'lyrics'))
    ent['hard_subs_confirmed'] = bool(level == 'confirmed')
    ent.setdefault('hard_sub_confidence', src.get('hard_sub_confidence'))
    if level == 'confirmed':
        note = src.get('hard_sub_note') or '已知画面硬字幕标记'
    elif level == 'lyrics':
        note = '标题/简介/标签带歌词字幕特征（未经抽帧确认）'
    elif level == 'mv':
        note = 'MV/PV 画面候选（未确认内嵌歌词字幕）'
    else:
        note = '同歌单高分人声歌曲补足（未确认内嵌歌词字幕）'
    ent['hard_sub_note'] = note
    for fk in ('_k_prio', '_k_tier', '_k_level', '_k_has_hint', '_wall_key', '_nt', '_nu', '_play_cnt'):
        ent.pop(fk, None)
    return ent


def _kara_pool_to_wall_item(it):
    """把候选池补进来的 K 歌候选转成屏保歌单条目（去掉 K 歌音频字段，保留歌词提示标记）。"""
    w = dict(it)
    for fk in ('_k_prio', '_k_tier', '_k_level', '_k_has_hint', '_wall_key', '_nt', '_nu'):
        w.pop(fk, None)
    for fk in ('orig_audio_path', 'accomp_audio_path', 'accomp_kind', 'assets_ready', 'orig_source', 'delay_offset_sec'):
        w.pop(fk, None)
    w['key'] = str(w.get('key') or w.get('bvid') or '')
    level, tier, has_hint, _prio = _kara_sort_meta(w)
    w['has_hardsub_hint'] = bool(has_hint)
    w['kara_candidate'] = True
    w['kara_candidate_level'] = level
    w['kara_candidate_tier'] = tier
    w['hard_subs'] = True if level in ('confirmed', 'lyrics') else None
    return w


# ---------------------------------------------------------------------------
# 屏保 / K歌歌单扩展：本地歌单式永久保存 + 自动新增（只追加不覆盖）+ K歌子集自动同步
# ---------------------------------------------------------------------------
_KW_PREFS_FILE = 'kw_prefs.json'
DEFAULT_KW_PREFS = {
    'auto_mirror_kara': True,   # 屏保歌单加歌时，自动把有歌词/内嵌字幕证据的同步进 K歌歌单（K歌歌单是屏保歌单子集）
    'wall_auto_count': 8,       # 「自动新增 N 首」默认数量（屏保）
    'kara_auto_count': 6,       # 「自动新增 N 首」默认数量（K歌）
    'kara_auto_network': False, # K歌自动新增是否默认允许从全网按听歌习惯筛选
}


def _kw_prefs_path():
    return os.path.join(_curated_dir(), _KW_PREFS_FILE)


def get_kw_prefs():
    d = dict(DEFAULT_KW_PREFS)
    try:
        raw = _read_json(_kw_prefs_path(), {}) or {}
        if isinstance(raw, dict):
            if 'auto_mirror_kara' in raw:
                d['auto_mirror_kara'] = bool(raw.get('auto_mirror_kara'))
            if 'kara_auto_network' in raw:
                d['kara_auto_network'] = bool(raw.get('kara_auto_network'))
            for nk in ('wall_auto_count', 'kara_auto_count'):
                try:
                    d[nk] = max(1, min(60, int(raw.get(nk))))
                except Exception:
                    pass
    except Exception:
        pass
    return d


def set_kw_prefs(patch):
    d = get_kw_prefs()
    if isinstance(patch, dict):
        if 'auto_mirror_kara' in patch:
            d['auto_mirror_kara'] = bool(patch.get('auto_mirror_kara'))
        if 'kara_auto_network' in patch:
            d['kara_auto_network'] = bool(patch.get('kara_auto_network'))
        for nk in ('wall_auto_count', 'kara_auto_count'):
            if nk in patch:
                try:
                    d[nk] = max(1, min(60, int(patch.get(nk))))
                except Exception:
                    pass
    try:
        _write_json_atomic(_kw_prefs_path(), d)
    except Exception:
        pass
    return d


def _kw_is_kara_eligible(it):
    """判断是否适合进 K歌歌单：有歌词/内嵌字幕证据的人声歌曲（confirmed / lyrics / hard_subs 标记）。

    注意：手动从「当前播放 / 搜索」加入的条目只有标题/时长等少量字段，
    不能再要求完整音乐分区元数据，否则永远无法自动同步进 K歌歌单。
    """
    try:
        if not isinstance(it, dict) or it.get('valid') is False:
            return False
        confirmed = (it.get('hard_subs_confirmed') is True) or (it.get('hard_subs') is True)
        lvl = str(_lyric_hint_info(it).get('hint_level') or 'none')
        if not (confirmed or lvl in ('confirmed', 'lyrics')):
            return False
        title = str(it.get('title') or '').strip()
        if not title:
            return False
        try:
            dur = music_detect.parse_sec(it.get('duration') if it.get('duration') is not None else it.get('dur'))
        except Exception:
            dur = 0.0
        if dur and (dur < 35 or dur > 14400):
            return False
        tag_s = _tags_text(it)
        t_clean = _title_for_reject(title)
        tname = str(it.get('tname') or it.get('typename') or '')
        hard_txt = title + ' ' + tag_s + ' ' + tname
        if music_detect.HARD_REJECT_RX.search(hard_txt):
            return False
        if _EXTRA_REJECT_RX.search(t_clean):
            return False
        if _ACCOMP_ONLY_RX.search(t_clean):
            return False
        if _KARA_NO_VOCAL_RX.search(t_clean):
            return False
        # 元数据完整时再做一次严格歌曲判定，避免明显非歌曲混入 K歌
        rich = bool(it.get('tid') or it.get('tname') or it.get('typename') or it.get('tags') or it.get('tag')
                    or it.get('stat') or it.get('tags_summary'))
        if rich and not is_song_video(it, min_dur=35, max_dur=14400, for_karaoke=True):
            return False
        return True
    except Exception:
        return False


def _kw_clean_entry(it, reason_fallback='自动新增'):
    """把候选整理成可永久保存的歌单条目（保留热度/歌词提示字段，去掉内部辅助字段）。"""
    base = _clean_item_for_pl(it)
    ent = dict(it) if isinstance(it, dict) else {}
    for fk in list(ent.keys()):
        if fk.startswith('_'):
            ent.pop(fk, None)
    ent.update(base)
    ent['key'] = base['key'] or base['bvid']
    ent['bvid'] = base['bvid'] or base['key']
    ent['reason'] = str(it.get('reason') or '') or reason_fallback
    lvl = 'none'
    try:
        lvl = str(_lyric_hint_info(it).get('hint_level') or 'none')
    except Exception:
        pass
    ent['has_hardsub_hint'] = bool(lvl in ('confirmed', 'lyrics', 'mv'))
    if lvl in ('confirmed', 'lyrics', 'mv'):
        ent['hardsub_hint_level'] = lvl
    for k in ('tid', 'tname', 'tag', 'play', 'like', 'coin', 'favorite', 'danmaku', 'stat', 'reason_score',
              'folders', 'folder_names', 'page', 'cid', 'aid'):
        if k in it and k not in ent:
            ent[k] = it[k]
    return ent


def _kw_collect_new_candidates(pctx, count, existing_keys, existing_bvs, allow_network=False,
                               exclude_history=False, for_karaoke=False):
    """按已勾选来源 + 听歌喜好收集「不在现有歌单里」的新候选（已评分、已按来源过滤排序）。"""
    target = max(int(count) * 3, 24)
    base = []
    seen = set()
    try:
        deduped, _, _ = _gather_scored_candidates(pctx, target_count=target,
                                                  max_network_queries=(4 if allow_network else 0))
        for it in deduped:
            try:
                k = _canon_key(it)
            except Exception:
                continue
            if k and k not in seen:
                seen.add(k)
                base.append(it)
    except Exception:
        pass
    if allow_network:
        try:
            net_n = 4 if allow_network is True else max(1, min(4, int(allow_network)))
        except Exception:
            net_n = 4
        try:
            net_items = _fetch_network_candidates(net_n)
        except Exception:
            net_items = []
        for it in net_items:
            try:
                k = _canon_key(it)
            except Exception:
                continue
            if not k or k in seen:
                continue
            if not is_song_video(it, min_dur=35, max_dur=14400, for_karaoke=for_karaoke):
                continue
            # 听歌内容筛选：壁纸/屏保自动补歌走屏保场景；K歌路径保持既有严格筛选，不额外误杀
            if not for_karaoke and not _listen_allowed(it, scene='wallpaper_screensaver'):
                continue
            _remember_meta(it)
            try:
                sc = _score_candidate(it, pctx)
            except Exception:
                continue
            seen.add(k)
            base.append(sc)
    hist = set(pctx.get('play_map', {}).keys()) if exclude_history else set()
    out = []
    for it in base:
        try:
            if not isinstance(it, dict):
                continue
            if not is_song_video(it, min_dur=35, max_dur=14400, for_karaoke=for_karaoke):
                continue
            if not for_karaoke and not _listen_allowed(it, scene='wallpaper_screensaver'):
                continue
            k = _canon_key(it)
            bv = str(it.get('bvid') or '').strip()
            if not k and not bv:
                continue
            if k in existing_keys or (bv and bv in existing_bvs):
                continue
            if exclude_history and (bv in hist or k in hist):
                continue
            if for_karaoke and not _kw_is_kara_eligible(it):
                continue
            out.append(it)
        except Exception:
            continue
    try:
        out = _apply_sources_filter(out, pctx)
    except Exception:
        pass
    return out


def _kw_pick_new(cands, count, skip_keys=None, skip_bvs=None, dup_base=None):
    """从候选中挑出最多 count 首不重复的新歌（同 UP 主限流，避免同一作者刷屏）。"""
    picked = []
    seen_k = set(skip_keys or [])
    seen_b = set(skip_bvs or [])
    base_dup = list(dup_base or [])
    for cap in (3, 6, 999999):
        up_count = {}
        for p in picked:
            u = _norm_upper(p.get('upper'))
            up_count[u] = up_count.get(u, 0) + 1
        for it in cands:
            if len(picked) >= count:
                break
            try:
                k = _canon_key(it)
                bv = str(it.get('bvid') or '').strip()
            except Exception:
                continue
            if (k and k in seen_k) or (bv and bv in seen_b):
                continue
            if _dup_k_item(it, base_dup + picked):
                continue
            u = _norm_upper(it.get('upper'))
            if up_count.get(u, 0) >= cap:
                continue
            picked.append(it)
            if k:
                seen_k.add(k)
            if bv:
                seen_b.add(bv)
            up_count[u] = up_count.get(u, 0) + 1
        if len(picked) >= count:
            break
    return picked


def _kw_mirror_wall_to_kara(wall_entries, mirror=None):
    """把屏保歌单里带歌词/内嵌字幕证据的条目同步追加进 K歌歌单（已存在的跳过）。返回新增首数。"""
    if not wall_entries:
        return 0
    if mirror is None:
        mirror = bool(get_kw_prefs().get('auto_mirror_kara', True))
    if not mirror:
        return 0
    mirrored = 0
    try:
        kdoc = _read_json(_kara_path(), {}) or {}
        k_items = list(kdoc.get('items') or [])
        k_seen = set()
        for x in k_items:
            if isinstance(x, dict):
                k_seen.add(str(x.get('key') or ''))
                k_seen.add(str(x.get('bvid') or ''))
        changed = False
        for ent in wall_entries:
            if not _kw_is_kara_eligible(ent):
                continue
            kk = str(ent.get('key') or ent.get('bvid') or '')
            kb = str(ent.get('bvid') or '')
            if not kk and not kb:
                continue
            if (kk and kk in k_seen) or (kb and kb in k_seen):
                continue
            kent = _kara_regen_entry(ent, kk or kb)
            k_items.append(kent)
            if kk:
                k_seen.add(kk)
            if kb:
                k_seen.add(kb)
            mirrored += 1
            changed = True
        if changed:
            kbase = dict(kdoc) if isinstance(kdoc, dict) else {}
            kbase.setdefault('name', 'K歌硬字幕错时精选歌单')
            kbase['kind'] = 'karaoke_hardsub'
            kbase['updated_at'] = time.time()
            kbase['count'] = len(k_items)
            kbase.setdefault('default_offset_sec', DEFAULT_OFFSET_SEC)
            kbase['items'] = k_items
            _write_json_atomic(_kara_path(), kbase)
    except Exception:
        return 0
    return mirrored


def _kw_append_wallpaper(count, allow_network=False, exclude_history=False):
    """屏保歌单「自动新增 N 首」：只追加不覆盖，保留现有全部条目；适合同步的自动进 K歌歌单。"""
    doc = _read_json(_wall_path(), {}) or {}
    items = list(doc.get('items') or [])
    existing_keys = {str(x.get('key') or '') for x in items if isinstance(x, dict)}
    existing_bvs = {str(x.get('bvid') or '') for x in items if isinstance(x, dict) and x.get('bvid')}
    pctx = _build_preference_context()
    cands = _kw_collect_new_candidates(pctx, count, existing_keys, existing_bvs,
                                       allow_network=allow_network, exclude_history=exclude_history,
                                       for_karaoke=False)
    picked = _kw_pick_new(cands, count, existing_keys, existing_bvs, dup_base=items)
    added_entries = []
    for it in picked:
        ent = _kw_clean_entry(it)
        items.append(ent)
        added_entries.append(ent)
    if added_entries:
        base = dict(doc) if isinstance(doc, dict) else {}
        base.setdefault('name', '屏保精选歌单')
        base['kind'] = 'wallpaper'
        base['updated_at'] = time.time()
        base['count'] = len(items)
        base['items'] = items
        _write_json_atomic(_wall_path(), base)
    mirrored = _kw_mirror_wall_to_kara(added_entries) if added_entries else 0
    return {'added': len(added_entries), 'mirrored_kara': mirrored, 'wall_count': len(items)}


def _kw_append_karaoke(count, allow_network=False, exclude_history=False):
    """K歌歌单「自动新增 N 首」：先从屏保歌单内挑适合K歌的，再从本地库/全网（按来源与听歌习惯）补入并同步进屏保。
    只追加不覆盖；始终保证 K歌歌单 ⊂ 屏保歌单。"""
    kdoc = _read_json(_kara_path(), {}) or {}
    k_items = list(kdoc.get('items') or [])
    k_seen = set()
    for x in k_items:
        if isinstance(x, dict):
            k_seen.add(str(x.get('key') or ''))
            k_seen.add(str(x.get('bvid') or ''))
    wdoc = _read_json(_wall_path(), {}) or {}
    w_items = list(wdoc.get('items') or [])
    wall_keys_now = {str(x.get('key') or '') for x in w_items if isinstance(x, dict)}
    wall_bvs_now = {str(x.get('bvid') or '') for x in w_items if isinstance(x, dict) and x.get('bvid')}

    picked_wall = []
    cands_w = []
    for x in w_items:
        try:
            if not isinstance(x, dict):
                continue
            xk = str(x.get('key') or x.get('bvid') or '')
            xb = str(x.get('bvid') or '')
            if not xk and not xb:
                continue
            if (xk and xk in k_seen) or (xb and xb in k_seen):
                continue
            if not _kw_is_kara_eligible(x):
                continue
            wc = dict(x)
            wc['key'] = xk or xb
            wc['bvid'] = xb or xk
            lvl, tier, has_hint, prio = _kara_sort_meta(wc)
            wc['_k_tier'] = tier
            wc['_k_prio'] = prio
            cands_w.append(wc)
        except Exception:
            continue
    cands_w.sort(key=lambda z: (-int(z.get('_k_tier') or 0), -float(z.get('_k_prio') or 0.0)))
    cands_w = _dedup_songs(cands_w)
    picked_wall = _kw_pick_new(cands_w, count, k_seen, set(), dup_base=k_items)

    added_entries = []
    for it in picked_wall:
        kk = str(it.get('key') or it.get('bvid') or '')
        ent = _kara_regen_entry(it, kk)
        k_items.append(ent)
        added_entries.append(ent)
        k_seen.add(kk)
        k_seen.add(str(it.get('bvid') or ''))

    remain = count - len(added_entries)
    external_wall_added = 0
    if remain > 0:
        try:
            pctx = _build_preference_context()
        except Exception:
            pctx = None
        exclude_keys = set(k_seen) | set(wall_keys_now)
        exclude_bvs = set(wall_bvs_now)
        cands_ext = []
        if pctx is not None:
            try:
                cands_ext = _kw_collect_new_candidates(pctx, remain, exclude_keys, exclude_bvs,
                                                       allow_network=allow_network,
                                                       exclude_history=exclude_history, for_karaoke=True)
            except Exception:
                cands_ext = []
        picked_ext = _kw_pick_new(cands_ext, remain, exclude_keys, exclude_bvs, dup_base=k_items + added_entries)
        for it in picked_ext:
            wk = str(it.get('key') or it.get('bvid') or '')
            w_ent = _kara_pool_to_wall_item(dict(it))
            w_ent['key'] = wk or str(w_ent.get('bvid') or '')
            w_ent['bvid'] = str(w_ent.get('bvid') or w_ent['key'])
            w_ent['reason'] = str(w_ent.get('reason') or 'K歌自动新增同步')
            k_ent = _kara_regen_entry(dict(it), w_ent['key'])
            k_items.append(k_ent)
            added_entries.append(k_ent)
            w_items.append(w_ent)
            external_wall_added += 1
            k_seen.add(w_ent['key'])
            k_seen.add(w_ent['bvid'])

    if added_entries:
        # 二次确认：K歌条目只保留存在于屏保歌单中的（保持 K歌歌单 ⊂ 屏保歌单）
        w_final_seen = set()
        for x in w_items:
            if isinstance(x, dict):
                w_final_seen.add(str(x.get('key') or ''))
                w_final_seen.add(str(x.get('bvid') or ''))
        k_items = [x for x in k_items
                   if isinstance(x, dict) and (str(x.get('key') or '') in w_final_seen or str(x.get('bvid') or '') in w_final_seen)]
        wbase = dict(wdoc) if isinstance(wdoc, dict) else {}
        wbase.setdefault('name', '屏保精选歌单')
        wbase['kind'] = 'wallpaper'
        wbase['updated_at'] = time.time()
        wbase['count'] = len(w_items)
        wbase['items'] = w_items
        _write_json_atomic(_wall_path(), wbase)
        kbase = dict(kdoc) if isinstance(kdoc, dict) else {}
        kbase.setdefault('name', 'K歌硬字幕错时精选歌单')
        kbase['kind'] = 'karaoke_hardsub'
        kbase['updated_at'] = time.time()
        kbase['count'] = len(k_items)
        kbase.setdefault('default_offset_sec', DEFAULT_OFFSET_SEC)
        kbase['items'] = k_items
        _write_json_atomic(_kara_path(), kbase)
    return {'added': len(added_entries), 'from_wall': len(picked_wall), 'from_pool': external_wall_added,
            'wall_added': external_wall_added, 'wall_count': len(w_items), 'kara_count': len(k_items)}


def edit_playlist(kind, action, body=None):
    body = body or {}
    kind = str(kind or '').strip()
    if kind in ('karaoke_hardsub', 'kara', 'ktv_hardsub', 'k歌'):
        kind = 'karaoke'
    elif kind in ('wall', '屏保'):
        kind = 'wallpaper'
    if kind not in ('wallpaper', 'karaoke'):
        return {'ok': False, 'error': 'kind 必须是 wallpaper 或 karaoke'}
    path = _kara_path() if kind == 'karaoke' else _wall_path()
    doc = _read_json(path, {}) or {}
    items = list(doc.get('items') or [])

    def _save(new_items):
        doc2 = dict(doc)
        doc2['updated_at'] = time.time()
        doc2['count'] = len(new_items)
        doc2['items'] = new_items
        _write_json_atomic(path, doc2)
        return playlist_as_result(kind)

    if action == 'add_items':
        raw_list = body.get('items') or []
        if not isinstance(raw_list, list) or not raw_list:
            return {'ok': False, 'error': '没有要添加的歌曲'}
        existing = {str(x.get('key') or x.get('bvid') or '') for x in items}
        added = 0
        skipped = 0
        mirror_cands = []
        for raw in raw_list[:30]:
            it = _clean_item_for_pl(raw)
            if not it['key'] and not it['bvid']:
                continue
            k = it['key'] or it['bvid']
            it['key'] = k
            if k in existing or it['bvid'] in existing:
                skipped += 1
                continue
            existing.add(k)
            if kind == 'karaoke':
                it['delay_offset_sec'] = DEFAULT_OFFSET_SEC
                it['hard_subs'] = bool(raw.get('hard_subs'))
                # 尝试秒级准备本地原唱缓存路径（不现场消音、不阻塞加歌；本地没缓存的原唱标记可后台补产）
                lp = cache_media_local(it['bvid']) or cache_media_local(k)
                if lp and os.path.isfile(lp):
                    it['orig_audio_path'] = lp
                it.setdefault('accomp_audio_path', '')
                it['accomp_kind'] = 'none'
                it['assets_ready'] = False
            else:
                it['reason'] = str(raw.get('reason') or '') or '手动添加'
                # 屏保歌单加歌时：记录带歌词/内嵌字幕证据的条目，保存后自动同步进 K歌歌单（K歌 ⊂ 屏保）
                try:
                    elig = dict(raw) if isinstance(raw, dict) else {}
                    elig.update(it)
                    if _kw_is_kara_eligible(elig):
                        mirror_cands.append((it['key'], elig))
                except Exception:
                    pass
            items.append(it)
            added += 1
        res = _save(items)
        res['added'] = added
        res['skipped'] = skipped
        mirrored = _kw_mirror_wall_to_kara([e for _k, e in mirror_cands]) if (kind == 'wallpaper' and mirror_cands) else 0
        res['mirrored_kara'] = mirrored
        res['msg'] = ('已加入 %d 首（跳过重复 %d 首）' % (added, skipped)) if added else ('没有新加入的歌曲（重复 %d 首）' % skipped)
        if mirrored:
            res['msg'] += '；已自动把 %d 首带歌词/内嵌字幕的同步加入 K歌歌单' % mirrored
        return res

    if action == 'prepare_one':
        # 给 K歌歌单中某一首歌补产本地原唱与伴奏音频（同步执行单首，几秒完成）
        key = str(body.get('key') or '')
        ent = None
        rest = []
        for x in items:
            if not ent and str(x.get('key')) == key:
                ent = dict(x)
            else:
                rest.append(x)
        if not ent:
            return {'ok': False, 'error': '歌单里找不到这首歌'}
        new_ent = prepare_kara_assets(ent, offset_sec=float(ent.get('delay_offset_sec') or DEFAULT_OFFSET_SEC), allow_download=True, allow_v3_strip=False)
        # 重新读最新磁盘文件合并防覆盖用户中途操作
        doc_now = _read_json(path, {}) or {}
        cur_items = doc_now.get('items') or []
        merged = [new_ent if str(x.get('key')) == key else x for x in cur_items]
        res = _save(merged) if doc_now == doc else None
        if res is None:
            _write_json_atomic(path, dict(doc_now, items=merged, updated_at=time.time(), count=len(merged)))
            res = playlist_as_result(kind)
        res['msg'] = '本地原唱与伴奏音频已就绪' if new_ent.get('assets_ready') else '原唱已就绪，伴奏暂未生成'
        return res

    if action == 'remove':
        key = str(body.get('key') or '')
        new_items = [x for x in items if str(x.get('key')) != key]
        res = _save(new_items)
        res['msg'] = '已从歌单移除'
        return res

    if action == 'move':
        key = str(body.get('key') or '')
        d = -1 if int(body.get('dir') or 0) < 0 else 1
        new_items = list(items)
        idx = next((i for i, x in enumerate(new_items) if str(x.get('key')) == key), -1)
        if idx >= 0:
            ni = idx + d
            if 0 <= ni < len(new_items):
                new_items[idx], new_items[ni] = new_items[ni], new_items[idx]
        return _save(new_items)

    if action == 'clear':
        # 只清空歌单列表条目，绝不删除本地音频文件
        res = _save([])
        res['msg'] = '歌单已清空（本地音频文件未删除）'
        return res

    if action == 'set_prefs':
        # 保存扩展设置（屏保加歌自动同步K歌开关 / 自动新增默认数量 / 全网开关），与歌单数据同目录持久化
        raw_prefs = body.get('prefs') if isinstance(body.get('prefs'), dict) else body
        prefs = set_kw_prefs(raw_prefs)
        return {'ok': True, 'kind': kind, 'kw_prefs': prefs, 'msg': '扩展设置已保存'}

    if action in ('auto_add', 'append_auto'):
        # 按喜好/来源「自动新增 N 首」：只追加不覆盖现有歌单（永久保存，可日后从里面挑）
        try:
            cnt = int(body.get('count') or 0)
        except Exception:
            cnt = 0
        if cnt <= 0:
            prefs0 = get_kw_prefs()
            cnt = int(prefs0.get('kara_auto_count' if kind == 'karaoke' else 'wall_auto_count') or 8)
        cnt = max(1, min(60, cnt))
        allow_net = bool(body.get('network'))
        exclude_hist = bool(body.get('exclude_history'))
        if kind == 'wallpaper':
            info = _kw_append_wallpaper(cnt, allow_network=allow_net, exclude_history=exclude_hist)
            res = playlist_as_result('wallpaper')
            res.update({'added': info.get('added', 0), 'mirrored_kara': info.get('mirrored_kara', 0),
                        'wall_count': info.get('wall_count', 0)})
            if info.get('added'):
                res['msg'] = '已按喜好新增 %d 首到屏保歌单（现有歌单全部保留）' % info['added']
                if info.get('mirrored_kara'):
                    res['msg'] += '；其中 %d 首带歌词/字幕证据已同步进 K歌歌单' % info['mirrored_kara']
            else:
                res['msg'] = '没有筛到新的合适歌曲（现有歌单保持不变）；可放宽来源范围或勾选「允许全网」'
            return res
        info = _kw_append_karaoke(cnt, allow_network=allow_net, exclude_history=exclude_hist)
        res = playlist_as_result('karaoke')
        res.update({'added': info.get('added', 0), 'from_wall_count': info.get('from_wall', 0),
                    'from_pool_count': info.get('from_pool', 0), 'wall_added': info.get('wall_added', 0),
                    'wall_count': info.get('wall_count', 0)})
        if info.get('added'):
            res['msg'] = ('已按喜好新增 %d 首到 K歌歌单（屏保内挑选 %d 首 + 候选池/全网补入并同步进屏保 %d 首，现有歌单全部保留）'
                          % (info['added'], info.get('from_wall', 0), info.get('from_pool', 0)))
        else:
            res['msg'] = '没有筛到新的合适 K歌歌曲（现有歌单保持不变）；可放宽来源范围或勾选「允许全网」'
        return res

    if action == 'regen':
        cnt = int(body.get('count') or (16 if kind == 'karaoke' else 32))
        if kind == 'wallpaper':
            v_budget = max(20, min(28, int(cnt)))
            doc = generate_wallpaper_playlist(target_count=cnt, max_network_queries=1,
                                              max_wall_visual_checks=v_budget, save=True)
            res = playlist_as_result('wallpaper')
            hint_cnt = sum(1 for x in (doc.get('items') or []) if x.get('hard_subs_confirmed'))
            hint_t = sum(1 for x in (doc.get('items') or []) if x.get('has_hardsub_hint'))
            res['msg'] = '已重新生成屏保歌单 %d 首：全画面视觉确认硬字幕 %d 首（含歌词提示共 %d 首，检测覆盖左上/右上/中部/底部）' % (
                len(doc.get('items') or []), hint_cnt, hint_t)
            return res
        else:
            # K 歌优先作为当前屏保歌单的内含子集：先从屏保内筛 is_song_video(for_karaoke=True) 的人声歌曲，
            # 按歌词画面证据等级与综合分挑选；屏保内 K 歌候选不足时才从本地候选池补足，并把补入项同步追加到屏保尾部。
            cnt = max(1, min(60, cnt))
            wall_snapshot = get_wall_playlist()
            old_by_key = {str(x.get('key') or ''): x for x in items if isinstance(x, dict) and x.get('key')}
            old_by_bv = {str(x.get('bvid') or ''): x for x in items if isinstance(x, dict) and x.get('bvid')}

            wall_cands = []
            wall_seen_keys = set()
            wall_all_keys = set()
            wall_all_bvs = set()
            for wit in wall_snapshot:
                if not isinstance(wit, dict) or wit.get('valid') is False:
                    continue
                wk = str(wit.get('key') or wit.get('bvid') or '').strip()
                wbv = str(wit.get('bvid') or '').strip()
                if wk:
                    wall_all_keys.add(wk)
                if wbv:
                    wall_all_bvs.add(wbv)
                if not wk or wk in wall_seen_keys:
                    continue
                if not is_song_video(wit, min_dur=35, max_dur=14400, for_karaoke=True):
                    continue
                wall_seen_keys.add(wk)
                cand = dict(wit)
                cand['key'] = wk
                cand['_wall_key'] = wk
                level, tier, has_hint, prio = _kara_sort_meta(cand)
                cand['_k_level'] = level
                cand['_k_tier'] = tier
                cand['_k_has_hint'] = has_hint
                cand['_k_prio'] = prio
                wall_cands.append(cand)

            # 全画面视觉确认硬字幕（优先高分/有提示的屏保候选，预算默认 24 个，3 线程并行；已缓存秒回）
            try:
                from concurrent.futures import ThreadPoolExecutor, as_completed
                vis_budget = max(14, min(26, max(cnt, 20)))
                check_list = wall_cands[:vis_budget]
                if check_list:
                    res_map = {}
                    with ThreadPoolExecutor(max_workers=3, thread_name_prefix='kreg-hs') as ex:
                        futs = {ex.submit(detect_hardsub_full, dict(c), 7): str(c.get('key')) for c in check_list}
                        for fut in as_completed(futs):
                            try:
                                res_map[futs[fut]] = fut.result()
                            except Exception:
                                pass
                    for c in wall_cands:
                        r = res_map.get(str(c.get('key')))
                        if r and r.get('has'):
                            c['hard_subs_confirmed'] = True
                            c['hard_subs'] = True
                            c['hard_sub_confidence'] = round(float(r.get('conf') or 0), 3)
                            if r.get('zone'):
                                c['subtitle_zone'] = r.get('zone')
                            if r.get('box'):
                                c['subtitle_box'] = r.get('box')
                            c['_k_level'] = 'confirmed'
                            c['_k_tier'] = max(int(c.get('_k_tier') or 0), 4)
                            c['_k_prio'] = float(c.get('_k_prio') or 50) + 24.0
                        elif r is not None and not r.get('ok'):
                            pass
            except Exception:
                pass
            wall_cands.sort(key=lambda x: (-x.get('_k_tier', 0), -x.get('_k_prio', 0.0)))
            wall_cands = _dedup_songs(wall_cands)
            # 按优先级重排（_dedup_songs 保留字典内容但去掉辅助标题字段，不重排）
            wall_cands.sort(key=lambda x: (-x.get('_k_tier', 0), -x.get('_k_prio', 0.0)))

            chosen_meta = []
            for cand in wall_cands:
                if len(chosen_meta) >= cnt:
                    break
                if _dup_k_item(cand, [x[0] for x in chosen_meta]):
                    continue
                chosen_meta.append((cand, True))

            pool_supp_candidates = []
            if len(chosen_meta) < cnt:
                pctx = _build_preference_context()
                deduped, _, _ = _gather_scored_candidates(
                    pctx, target_count=max(cnt * 4, 64), max_network_queries=0)
                pool_raw = []
                for it in deduped:
                    if not is_song_video(it, min_dur=35, max_dur=14400, for_karaoke=True):
                        continue
                    pk = str(it.get('key') or it.get('bvid') or '').strip()
                    pbv = str(it.get('bvid') or '').strip()
                    if not pk or pk in wall_all_keys or (pbv and pbv in wall_all_bvs):
                        continue
                    cand = dict(it)
                    cand['key'] = pk
                    _remember_meta(cand)
                    level, tier, has_hint, prio = _kara_sort_meta(cand, pctx)
                    cand['_k_level'] = level
                    cand['_k_tier'] = tier
                    cand['_k_has_hint'] = has_hint
                    cand['_k_prio'] = prio
                    pool_raw.append(cand)
                pool_raw.sort(key=lambda x: (-x.get('_k_tier', 0), -x.get('_k_prio', 0.0)))
                pool_supp_candidates = _dedup_songs(pool_raw)
                pool_supp_candidates.sort(key=lambda x: (-x.get('_k_tier', 0), -x.get('_k_prio', 0.0)))

                # 屏保合理上限 64：只向尾部追加，不删除或改动用户已有/手动加入的屏保条目
                room = max(0, 64 - len(wall_snapshot))
                for cand in pool_supp_candidates:
                    if len(chosen_meta) >= cnt or room <= 0:
                        break
                    if _dup_k_item(cand, [x[0] for x in chosen_meta]):
                        continue
                    chosen_meta.append((cand, False))
                    room -= 1

            # 先把池子补足项追加进最新屏保歌单（重读磁盘防覆盖中途手动操作），再按最终屏保 key 集合收敛 K 歌列表
            wall_changed = False
            wall_added = 0
            pool_chosen = [c for c, from_w in chosen_meta if not from_w]
            if pool_chosen:
                wdoc_now = _read_json(_wall_path(), {}) or {}
                latest_wall = list(wdoc_now.get('items') or [])
                latest_keys = {str(x.get('key') or '') for x in latest_wall if isinstance(x, dict)}
                latest_bvs = {str(x.get('bvid') or '') for x in latest_wall if isinstance(x, dict) and x.get('bvid')}
                wall_cap_now = max(64, len(wall_snapshot))
                for cand in pool_chosen:
                    ck = str(cand.get('key') or '')
                    cbv = str(cand.get('bvid') or '')
                    if ck in latest_keys or (cbv and cbv in latest_bvs):
                        continue
                    if len(latest_wall) >= wall_cap_now:
                        break
                    wit_new = _kara_pool_to_wall_item(cand)
                    latest_wall.append(wit_new)
                    latest_keys.add(str(wit_new.get('key') or ''))
                    if cbv:
                        latest_bvs.add(cbv)
                    wall_changed = True
                    wall_added += 1
                if wall_changed:
                    base_wdoc = dict(wdoc_now) if isinstance(wdoc_now, dict) else {}
                    base_wdoc.setdefault('name', '屏保精选歌单')
                    base_wdoc['kind'] = 'wallpaper'
                    base_wdoc['updated_at'] = time.time()
                    base_wdoc['count'] = len(latest_wall)
                    base_wdoc['items'] = latest_wall
                    _write_json_atomic(_wall_path(), base_wdoc)

            final_wall_items = get_wall_playlist()
            final_wall_key_set = {str(x.get('key') or x.get('bvid') or '') for x in final_wall_items if isinstance(x, dict)}
            picked = []
            from_wall_cnt = 0
            from_pool_cnt = 0
            for cand, from_w in chosen_meta:
                wk = str(cand.get('_wall_key') or cand.get('key') or cand.get('bvid') or '')
                if wk not in final_wall_key_set:
                    continue
                old_ent = old_by_key.get(wk) or old_by_bv.get(str(cand.get('bvid') or ''))
                ent = _kara_regen_entry(cand, wk, old_ent=old_ent)
                picked.append(ent)
                if from_w:
                    from_wall_cnt += 1
                else:
                    from_pool_cnt += 1

            _write_json_atomic(path, {'name': 'K歌硬字幕错时精选歌单', 'kind': 'karaoke_hardsub', 'updated_at': time.time(),
                                      'count': len(picked), 'default_offset_sec': DEFAULT_OFFSET_SEC, 'items': picked})

            # 后台串行补齐未就绪音频：每次写完一首时重新读最新 JSON，仅合并该 key 的音频字段，
            # 保留 kara_candidate 等级与歌词提示字段，绝不恢复用户中途删除的歌或覆盖其它改动。
            def _fill_bg(target_keys):
                for kk in target_keys:
                    try:
                        cur = _read_json(path, {}) or {}
                        c_items = cur.get('items') or []
                        ent_now = next((x for x in c_items if str(x.get('key')) == kk), None)
                        if not ent_now:
                            continue
                        if ent_now.get('assets_ready') and ent_now.get('accomp_audio_path'):
                            continue
                        new_ent = prepare_kara_assets(ent_now, offset_sec=float(ent_now.get('delay_offset_sec') or DEFAULT_OFFSET_SEC),
                                                      allow_download=True, allow_v3_strip=False)
                        if not isinstance(new_ent, dict):
                            continue
                        cur2 = _read_json(path, {}) or {}
                        latest_items = cur2.get('items') or []
                        base_now = next((x for x in latest_items if str(x.get('key')) == kk), None)
                        if base_now is None:
                            # 用户在预产期间删掉了这首歌，直接跳过且不写盘
                            continue
                        merged_ent = dict(base_now)
                        for af in ('orig_audio_path', 'accomp_audio_path', 'accomp_kind', 'orig_source', 'assets_ready'):
                            if af in new_ent:
                                merged_ent[af] = new_ent[af]
                        if base_now.get('hard_sub_confidence') is None and new_ent.get('hard_sub_confidence') is not None:
                            merged_ent['hard_sub_confidence'] = new_ent.get('hard_sub_confidence')
                        merged = [merged_ent if str(x.get('key')) == kk else x for x in latest_items]
                        _write_json_atomic(path, dict(cur2, items=merged, updated_at=time.time(), count=len(merged)))
                        time.sleep(1.5)
                    except Exception:
                        continue

            keys_todo = [str(x.get('key')) for x in picked if not x.get('assets_ready')]
            if keys_todo:
                th = threading.Thread(target=_fill_bg, args=(keys_todo,), daemon=True)
                th.start()
            res = playlist_as_result('karaoke')
            res['msg'] = ('已重新生成 K歌歌单（%d 首：屏保内选取 %d 首、候选池补入并同步进屏保 %d 首，K歌歌单 ⊂ 屏保歌单），'
                          '正在后台串行预存本地原唱/伴奏音频' % (len(picked), from_wall_cnt, from_pool_cnt))
            res['bg_filling'] = len(keys_todo)
            res['wall_added'] = wall_added
            res['wall_count'] = len(final_wall_items)
            res['from_wall_count'] = from_wall_cnt
            res['from_pool_count'] = from_pool_cnt
            return res

    return {'ok': False, 'error': '不支持的 action: ' + str(action)}


_REC_POOL_CACHE = {'ts': 0.0, 'items': []}


def recommend_for(kind='karaoke', limit=10, seed=0):
    """根据用户播放习惯与口味联想推荐，挑出当前歌单里没有的纯歌曲供用户挑选添加。"""
    now = time.time()
    pool = []
    if now - _REC_POOL_CACHE['ts'] > 60.0 or not _REC_POOL_CACHE['items']:
        pctx = _build_preference_context()
        scored, _, _ = _gather_scored_candidates(pctx, target_count=140, max_network_queries=0)
        pool = [it for it in scored if it.get('bvid') and it.get('title')]
        _REC_POOL_CACHE['ts'] = now
        _REC_POOL_CACHE['items'] = pool
    else:
        pool = _REC_POOL_CACHE['items']
    cur = get_kara_playlist() if kind == 'karaoke' else get_wall_playlist()
    exist = {str(x.get('key') or x.get('bvid')) for x in cur}
    cands = []
    seen = set()
    for it in pool:
        k = str(it.get('key') or it.get('bvid'))
        if k in exist or k in seen:
            continue
        seen.add(k)
        cands.append(it)
    # 在 Top 高分候选池里按 seed 偏移循环抽样，点「换一批」能看到不同推荐
    lim = max(1, min(30, int(limit or 10)))
    if len(cands) > lim:
        s0 = int(seed or 0) % len(cands)
        rot = cands[s0:] + cands[:s0]
        # 取前 60 个不同切片做伪随机抽取保证每次不同且不总固定前 10 个
        import random as _rnd
        rng = _rnd.Random(int(seed or int(now)) * 7919 + 13)
        picks = rng.sample(rot[:min(90, len(rot))], min(lim, min(90, len(rot))))
    else:
        picks = cands
    out = []
    for it in picks[:lim]:
        d = _clean_item_for_pl(it)
        d['reason'] = it.get('reason') or '口味联想'
        out.append(d)
    return {'ok': True, 'items': out, 'total_pool': len(cands)}


def source_counts():
    """只读统计各来源在本地已收录的 BV 集合数量（供前端复选框显示真实数量）。"""
    try:
        pctx = _build_preference_context()
        sets = _source_bv_sets(pctx)
        return {k: len(v) for k, v in sets.items()}
    except Exception:
        return {k: 0 for k in DEFAULT_SOURCES}
