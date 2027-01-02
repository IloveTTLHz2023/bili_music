# -*- coding: utf-8 -*-
"""智能字幕自动生成引擎：按视频类型、音频内容与性能预算自动选择识曲、原词对轴或 AI 听写拼接。

设计目标：
1. 标题不可信（如「Windows Media Player 音乐可视化」）时绝不盲信标题搜歌，必须先听音频核验。
2. 缓存命中也要区分「用户手动校对 / 已经音频核验」与「未核验可疑曲库匹配」，后者前台秒回不阻塞、后台自动纠错。
3. 变速、加长前奏、剪辑段落用纯 Python 最小二乘拟合线性变换（scale, shift），再结合逐字时间戳逐句独立吸附。
4. GMV / MMD / 串烧 / 二创翻唱采用「原词 + 本曲 AI 听写」混合拼接：唱得像原词的句子用干净原词，改词与新增句直接保留真实人声听写。
5. 所有本地 Whisper 识别严格串行并经过 moni_log.gpu_slot 唯一槽位保护；手动「生成字幕」自动抢占后台预生成优先级。
"""
import bisect
import difflib
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor

# ---------------------------------------------------------------------------
# 常量与默认配置
# ---------------------------------------------------------------------------
BUDGETS = ('eco', 'balanced', 'fast')
DEFAULT_CFG = {
    'budget': 'balanced',
    'auto_pregen': True,
    'max_cache_mb': 500,
    'auto_align_on_play': True,
}
VIDEO_TYPE_LABELS = {
    'generic_title': '通用/不可信标题（需听音频识歌）',
    'montage_gmv_cover': 'GMV/MMD/混剪串烧或二创翻唱',
    'edited_version': '剪辑/变速/现场改编版',
    'regular_song': '常规单曲',
    'non_music': '非音乐视频（科普/军事/历史/影视/游戏/教程等，无需歌词）',
    'instrumental': '纯音乐/演奏/伴奏（无唱词）',
}

# W46 细分类标签（category → 中文标签），UI 与统计用
CATEGORY_LABELS = {
    'non_music': '非音乐视频',
    'instrumental': '纯音乐/演奏/伴奏',
    'collection': '多首合集/串烧/连播',
    'montage': 'GMV/MMD/混剪/二创',
    'live': '现场/Live 版',
    'remix': 'DJ/Remix/变速版',
    'cover': '翻唱/AI 翻唱',
    'ai_music': 'AI 音乐/合成翻唱',
    'vocaloid': 'VOCALOID/虚拟歌手',
    'original': '原创音乐',
    'regular_song': '常规单曲',
}

_GENERIC_TITLE_RE = re.compile(
    r'Windows\s*Media\s*Player|音乐可视化|可视化|Audio\s*Visualizer|AudioVisualizer|Visualizer|'
    r'Audio\s*Spectrum|纯享音频|音频可视化|bgm\s*音频', re.I)
_GENERIC_STRIP_RE = re.compile(
    r'Windows\s*Media\s*Player|Audio\s*Spectrum|Audio\s*Visualizer|Visualizer|音乐可视化|音频可视化|可视化|'
    r'纯享音频|纯享|音频|播放器|试听|音乐|歌曲|分享|推荐|无损|高音质|音质|耳机|bgm|music|song|'
    r'【[^】]*】|\[[^\]]*\]|（[^）]*）|\([^)]*\)', re.I)
_GENERIC_WORDS = {'', '可视化', '音乐', '歌曲', '试听', '音频', '纯享', '纯享音频', '播放器', 'bgm', 'music', 'song'}

_MONTAGE_RE = re.compile(
    r'GMV|MAD|MMD|AMV|手书|串烧|混剪|合集|大赏|每周|多首|拼接|组曲|メドレー|medley|'
    r'AI\s*翻唱|AI.{0,8}唱|填词|二创|改词|盘点', re.I)
_EDITED_RE = re.compile(
    r'(?<![A-Za-z])Live(?![A-Za-z])|现场|变速|加速|降速|慢速|升调|降调|倍速|\d+(?:\.\d+)?\s*[xX倍]|'
    r'(?<![A-Za-z])DJ(?![A-Za-z])|Remix|剪辑|加长|前奏|Remix', re.I)
# 「前奏」单独出现不一定是剪辑版，精确匹配加长前奏/完整版剪辑等
_EDITED_STRICT_RE = re.compile(
    r'(?<![A-Za-z])Live(?![A-Za-z])|现场|变速|加速|降速|慢速|升调|降调|倍速|\d+(?:\.\d+)?\s*[xX倍]|'
    r'(?<![A-Za-z])DJ(?![A-Za-z])|Remix|剪辑|加长|完整版', re.I)
# 现场/Live 版专用识别：live 现场/演唱会/巡演/不插电。候选 match、歌曲标题、视频标题任一命中都按现场版严格重锚。
_LIVE_RE = re.compile(
    r'(?<![A-Za-z])Live(?![A-Za-z])|现场|演唱会|巡演|音乐会|unplugged|不插电|(?<![A-Za-z])tour(?![A-Za-z])', re.I)

# ---- W46 细分类型识别（标题/分区/时长综合判定；纯函数，可离线测试）----
_W46_MUSIC_TAGS = {'翻唱', '音乐综合', 'AI音乐', '演奏', 'VOCALOID·UTAU', '原创音乐', 'MV', '电台', '音乐现场', '乐评盘点', '音乐教学'}
_W46_COLLECT_RE = re.compile(r'合集|串烧|连播|一口气听|一口气听完|轮番|大赏|精选集|歌单|歌曲集|专辑|金曲|medley|メドレー|组曲', re.I)
_W46_MIX_RE = re.compile(r'GMV|MAD|MMD|AMV|手书|混剪|二创|改词|填词|鬼畜|音mAd', re.I)
_W46_INST_RE = re.compile(
    r'纯音乐|伴奏|演奏|钢琴|四手联弹|交响|管弦|指弹|电吉他|木吉他|小提琴|大提琴|唢呐|古筝|古琴|二胡|竹笛|笛子|琵琶|箫|'
    r'架子鼓|鼓组|手碟|口琴|手风琴|音乐可视化|8-?bit|红白机音源|氛围音乐|轻音乐|助眠|白噪音|原声|\bost\b|无人声|instrumental', re.I)
_W46_DJ_RE = re.compile(
    r'(?<![A-Za-z])dj(?![A-Za-z])|remix|re-mix|升\d*key|降\d*key|升调|降调|倍速版|\d+(?:\.\d+)?\s*[xX]\b|'
    r'nightcore|慢摇|8d|环绕版|mashup|混音版', re.I)
_W46_COVER_RE = re.compile(r'翻唱|cover|重制版|翻自|改编|remake|AI克隆|填词', re.I)
_W46_AIMUS_RE = re.compile(r'AI音乐|AI翻唱|AI克隆|【AI[^】]{0,8}】|/AI|AI\s*翻唱|AI\s*孙燕姿|AI東', re.I)
_W46_VOCALOID_RE = re.compile(r'vocaloid|utau|初音|镜音|巡音|洛天依|乐正绫|言和|虚拟歌手|星尘|赤羽|诗岸|可不', re.I)
_W46_NONMUSIC_RE = re.compile(
    r'科普|物理|化学|量子|原子|粒子|相对论|引力|黑洞|宇宙|天文|星系|行星|陨石|地质|火山|地震|板块|古生物|恐龙|化石|进化|基因|DNA|细胞|病毒|疫苗|医学|疾病|'
    r'历史|古代|王朝|皇帝|战史|战争|战役|海战|陆战|空战|战术|战略|军事|军武|海军|空军|陆军|航母|战列舰|驱逐舰|潜艇|坦克|战机|导弹|火箭|卫星|航天|阅兵|红外弹|弹药|手枪|步枪|装甲|火炮|'
    r'地理|国家|城市|民族|文化|宗教|哲学|心理|社会|经济|金融|股票|基金|A股|港股|美股|收盘|盘前|点评|财报|宏观经济|楼市|房价|买房|房贷|贷款|利率|通胀|央行|'
    r'编程|代码|算法|数据结构|教程|教学|课程|讲解|渲染|工具|软件|使用|实战|项目|面试|求职|职场|考研|高考|中考|小学|初中|高中|大学|英语|单词|语法|学习|读书|书评|'
    r'游戏|实况|攻略|通关|速通|解说|开箱|拆箱|评测|测评|横评|上手|真机|手机|电脑|显卡|cpu|装机|硬件|系统|'
    r'汽车|车展|新能源|电车|燃油车|suv|试驾|改装|维修|保养|'
    r'电影|影视|电视剧|纪录片|动漫|番剧|动画片|新番|漫画|小说|有声书|朗读|播客|访谈|讲座|辩论|演讲|新闻|时事|评论|热点|吃瓜|剧情|'
    r'为什么|为何|如何|怎样|怎么|是不是|能否|居然|竟然|到底|揭秘|真相|原理|冷知识|知识|硬核|深度|解析|分析|可行性|'
    r'整活|恶搞|剧情向|求生|生存|挑战|日常|vlog|旅行|美食|做饭|菜谱|探店|健身|运动|篮球|足球|世界杯|nba|空难|事故|刑侦|案件', re.I)
_W46_MUSIC_SIG_RE = re.compile(
    r'《|》|歌|曲|唱|音乐|MV|PV|翻唱|remix|DJ|Live|现场|演奏|纯音乐|伴奏|OST|原声|BGM|VOCALOID|初音|小曲|神曲|な|の|'
    r'music\s*video|official\s*(?:mv|audio)|lyrics?\s*video', re.I)


def _w46_fine_category(item):
    """W46：按标题关键词 + B 站分区标签（tname）+ 收藏分类（cat） + 时长判定细分类。

    返回 (category, reason)。非音乐判定优先于音乐类（没有音乐分区且无歌名/歌/曲等音乐特征才判非音乐），
    避免把知识/军事/历史/影视/游戏/教程等收藏误当常规单曲。
    """
    title = str(item.get('title') or '').strip()
    tn = str(item.get('tname') or item.get('tname_v2') or '').strip()
    cat = str(item.get('cat') or '').strip()
    try:
        dur = float(item.get('duration') or item.get('dur') or 0)
    except Exception:
        dur = 0.0
    has_tag = tn in _W46_MUSIC_TAGS
    music_cat = (cat == 'music')
    nm = _W46_NONMUSIC_RE.search(title)
    msig = _W46_MUSIC_SIG_RE.search(title)
    music_ctx = has_tag or music_cat or bool(msig)
    marks = len(re.findall(r'《[^》]{1,30}》', title))

    if not has_tag:
        if nm and (not music_cat or not re.search(
                r'《|翻唱|DJ|Remix|Live|纯音乐|演奏|伴奏|VOCALOID|初音|MV|PV|OST|原声', title, re.I)):
            return ('non_music', '标题命中非音乐词「%s」且非音乐分区，按非音乐视频处理' % nm.group(0))
        # W111：adhoc 视频（item_from_bvid 硬编码 cat='other' 占位）的 'other' 并非真实「非音乐收藏分类」，
        # 标题无中文《》/歌/曲字样的外语歌、符号化标题极常见；无明确非音乐词 nm 时不按占位分类误杀。
        if not music_cat and not msig and dur >= 180 and not item.get('adhoc'):
            return ('non_music', '收藏分类非音乐且标题无歌曲特征（时长 %d 秒），按非音乐视频处理' % int(dur))
        if not music_cat and dur >= 1200:
            return ('non_music', '无音乐分区且时长 %d 分钟，按非音乐长视频处理' % int(dur // 60))
    if ((_W46_COLLECT_RE.search(title) and dur >= 700 and music_ctx)
            or (marks >= 4 and dur >= 600)
            or (tn in ('翻唱', '音乐综合', '电台', '演奏') and dur >= 1500)
            or (dur >= 3600 and has_tag)):
        return ('collection', '含合集/串烧/连播特征或超长时长（%d 分钟、%d 个歌名），按多首合集处理' % (int(dur // 60), marks))
    if _W46_MIX_RE.search(title) and (music_ctx or not has_tag):
        return ('montage', '标题含 GMV/MMD/混剪/二创/改词特征，按混剪二创处理')
    if tn == '音乐现场' or (_LIVE_RE.search(title) and music_ctx):
        return ('live', '标题或分区为现场/Live/演唱会，按现场版处理')
    if tn == '演奏' or (_W46_INST_RE.search(title) and music_ctx):
        if not (_W46_COVER_RE.search(title) and not re.search(r'伴奏|纯音乐|钢琴|演奏|交响|bit|器乐', title, re.I)):
            return ('instrumental', '分区或标题为纯音乐/演奏/伴奏（乐器或纯音源），按纯音乐处理')
    if _W46_DJ_RE.search(title) and (music_ctx or not has_tag):
        return ('remix', '标题含 DJ/Remix/升降调/倍速 特征，按变速混音版处理')
    if tn == '翻唱' or (_W46_COVER_RE.search(title) and music_ctx):
        return ('cover', '分区或标题为翻唱/改词/AI 翻唱，按翻唱版处理')
    if tn == 'AI音乐' or (_W46_AIMUS_RE.search(title) and music_ctx):
        return ('ai_music', '分区或标题为 AI 音乐/合成翻唱，按 AI 音乐处理')
    if tn == 'VOCALOID·UTAU' or _W46_VOCALOID_RE.search(title):
        return ('vocaloid', '分区或标题为 VOCALOID/虚拟歌手，按虚拟歌姬曲目处理')
    if tn == '原创音乐':
        return ('original', '分区为原创音乐，按原创单曲处理')
    return ('regular_song', '标题具备可识别的单曲特征，优先匹配原曲歌词，并用音频人声文本核验防错配、逐字时间戳校准轴。')


def is_live_like(item=None, text=''):
    """是否现场/演唱会版（标题、候选 match、对齐说明等任一命中）。纯函数，可离线测试。"""
    title_txt = ''
    if isinstance(item, dict):
        try:
            _pc = int(item.get('pages_count') or 0)
        except Exception:
            _pc = 0
        _keys = ('title', 'part', 'desc') if _pc > 1 else ('title', 'search_title', 'part', 'desc')
        title_txt = ' '.join(str(item.get(k) or '') for k in _keys)
    elif isinstance(item, str):
        title_txt = item
    return bool(_LIVE_RE.search(title_txt) or _LIVE_RE.search(str(text or '')))

_KANA_RE = re.compile(r'[\u3040-\u30ff]')
_STOCK_ASR_RE = re.compile(
    r'^(?:ご視聴ありがとうございました|ご視聴ありがとうございます|最後までご視聴ありがとうございました|'
    r'チャンネル登録よろしくお願いします|Thank\s+you\s+for\s+watching\.?|Thanks\s+for\s+watching\.?|'
    r'字幕志愿者.*|优优独播剧场.*|продолжение\s+следует.*|'
    # W90：Whisper 幻听模板
    r'Transcription\s+by\s+CastingWords.*|CastingWords.*|Amara\.org.*|We[\'’]?ll\s+be\s+right\s+back\.?|'
    r'Please\s+subscribe.*|Subtitles?\s+by.*|Transcribed\s+by.*)$', re.I)
_MUSIC_ONLY_RE = re.compile(r'^(?:\[?\s*(?:音乐|纯音乐|伴奏|音楽|楽曲|BGM|Music)\s*\]?|[♪♫~～\s.…。、・]+)$', re.I)
# W18-L：Whisper 在长静音/前奏里常见的孤立短幻听（仅当两侧都是大段静音时才剔除，避免误删真歌词）
_ASR_FILLER_RE = re.compile(
    r'^(?:i\s+don\'?t\s+know|here\s+we\s+go|thank\s+you|thanks?|let\'?s\s+get\s+started|'
    r'you\'?re\s+welcome|good\s*(?:night|bye)|we\'?ll\s+be\s+right\s+back|see\s+you\s+(?:next\s+time|soon))'
    r'[.!?。！？,，\s]*$', re.I)
_ASR_CJK_CLS = r'\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af'
_ASR_CJK_RUN_RE = re.compile('[' + _ASR_CJK_CLS + ']+')
_ASR_LAT_RUN_RE = re.compile(r"[A-Za-z0-9'’]+")


def _split_asr_text_chunks(txt):
    """W18-L：把过长/中英日混排的 ASR 合并句拆成自然断句（纯文本规则，不依赖具体曲目）。

    仅当整句明显过长或 CJK 与拉丁混排时才拆；按标点/空格/脚本切换边界切，再按长度上限合并，
    保持原文字符不丢不改，只重新断句（供后续按时间分配）。
    """
    s = re.sub(r'\s+', ' ', str(txt or '')).strip()
    if not s:
        return [s]
    norm = _norm_match(s)
    cjk_n = len(_ASR_CJK_RUN_RE.findall(s)) and sum(len(x) for x in _ASR_CJK_RUN_RE.findall(s))
    lat_n = len(re.findall(r'[A-Za-z]', s))
    if not ((cjk_n and len(norm) >= 22) or (cjk_n and lat_n >= 3 and len(norm) >= 14) or len(norm) >= 72):
        return [s]
    raw_tokens = re.findall(r'\s+|[' + _ASR_CJK_CLS + "]+|[A-Za-z0-9'’]+|[^\\sA-Za-z0-9" + _ASR_CJK_CLS + ']+', s)
    tokens = []
    for tk in raw_tokens:
        if tk.isspace():
            tokens.append(' ')
        elif _ASR_CJK_RUN_RE.fullmatch(tk) and len(tk) > 18:
            for i in range(0, len(tk), 16):
                tokens.append(tk[i:i + 16])
        else:
            tokens.append(tk)

    def _fam(tk):
        if _ASR_CJK_RUN_RE.search(tk):
            return 'cjk'
        if re.search(r'[A-Za-z0-9]', tk):
            return 'lat'
        return 'punct'

    def _nl(x):
        return len(_norm_match(x))

    chunks, cur, cur_fam, want_sp = [], '', '', False

    def _flush():
        nonlocal cur, cur_fam, want_sp
        c = cur.strip()
        if c:
            chunks.append(c)
        cur, cur_fam, want_sp = '', '', False

    for tk in tokens:
        if tk == ' ':
            want_sp = True
            continue
        f = _fam(tk)
        if f == 'punct':
            cur += tk
            want_sp = False
            if tk in '。！？!?；;' and _nl(cur) >= 6:
                _flush()
            continue
        need_sp = bool(cur) and (want_sp or ((f == 'lat' or cur_fam == 'lat') and not cur.endswith(('-', "'", '’', '/'))))
        joiner = ' ' if need_sp else ''
        cand = cur + (joiner if cur else '') + tk
        limit = 34 if f == 'lat' else 16
        fam_switch = bool(cur and cur_fam and f != cur_fam and _nl(cur) >= 5)
        too_long = _nl(cand) > limit and _nl(cur) >= 3
        if cur and (fam_switch or too_long):
            _flush()
            cur, cur_fam = tk, f
        else:
            cur = cand
            cur_fam = cur_fam or f
        want_sp = False
    _flush()
    out = []
    for c in chunks:
        c = c.strip()
        if not c:
            continue
        if out and _nl(c) < 2:
            out[-1] = out[-1] + (' ' if re.search(r'[A-Za-z0-9]$', out[-1]) and re.match(r"[A-Za-z0-9]", c) else '') + c
        else:
            out.append(c)
    if len(out) > 1 and _nl(out[0]) < 2:
        out[1] = out[0] + ' ' + out[1]
        out.pop(0)
    return out if len(out) > 1 else [s]


def _split_long_asr_line(t0, txt, t1):
    """把单条过长的 ASR 行拆成多条并按原字数比例分配起止时间；普通行原样返回。"""
    chunks = _split_asr_text_chunks(txt)
    if len(chunks) <= 1:
        return [[round(float(t0), 2), str(txt or '').strip(), round(float(t1 or 0), 2)]]
    t0 = round(float(t0), 2)
    total = sum(max(1, len(_norm_match(c))) for c in chunks)
    end = float(t1) if t1 and float(t1) > t0 + 0.1 else round(t0 + max(1.2, total * 0.18), 2)
    span = max(0.6, end - t0)
    cur = t0
    out = []
    for c in chunks:
        w = max(1, len(_norm_match(c)))
        dur = span * w / float(total)
        nt = round(cur + dur, 2)
        if nt <= cur + 0.05:
            nt = round(cur + 0.2, 2)
        out.append([round(cur, 2), c, nt])
        cur = nt
    out[-1][2] = round(max(out[-1][2], end), 2)
    return out

# ---------------------------------------------------------------------------
# 运行期状态（全部内存态，不阻塞模块导入）
# ---------------------------------------------------------------------------
_LOCK = threading.RLock()
_KEY_LOCKS = {}
_RUNNING = {}            # key -> {'token', 'manual', 'started', 'title'}
_STATUS = {}             # key -> 状态字典（含最近一次完成 result）
_FAIL_TS = {}            # key -> 最近一次失败时间，避免前台轮询触发无限重跑
_CANCEL_TS = {}          # key -> 最近一次显式取消时间戳（取消后的旧任务即使 manual_task 也立即让位）
_MANUAL_RUNNING = {}     # 正在执行的手动任务 key -> token
_FOREGROUND_RUNNING = {}  # 正在执行的前台优先任务（当前播放曲/跟随当前曲/手动）key -> {'token','started','manual','reason'}
_CURRENT_PLAY = {'key': '', 'ts': 0.0}
_MANUAL_PRIORITY = {'key': '', 'ts': 0.0, 'token': None}
_FOREGROUND_PRIORITY = {'key': '', 'ts': 0.0, 'reason': ''}
_CFG_LOCK = threading.RLock()


class VideoClass(dict):
    """视频分类结果：既支持 v['video_type']，也兼容 v == 'generic_title' 的字符串比较。"""

    def __eq__(self, other):
        if isinstance(other, str):
            return self.get('video_type') == other
        return dict.__eq__(self, other)

    def __str__(self):
        return str(self.get('video_type') or '')


class VerifyResult(dict):
    """候选歌词音频核验结果：支持 bool(vr) 直接判断通过与否。"""

    def __bool__(self):
        return bool(self.get('ok'))

    def __eq__(self, other):
        if isinstance(other, bool):
            return bool(self.get('ok')) is other
        return dict.__eq__(self, other)


class _Preempted(Exception):
    """后台低优先任务在检查点检测到手动任务或当前曲切换，主动让位。"""


# ---------------------------------------------------------------------------
# 基础工具与依赖延迟加载
# ---------------------------------------------------------------------------
def _lyr():
    import lyrics
    return lyrics


def _ml():
    import moni_log
    return moni_log


def _songid():
    import song_id
    return song_id


def _safe_key(key):
    return re.sub(r'[^0-9A-Za-z_\-]', '_', str(key or 'x'))


def _item_key(item):
    return str((item or {}).get('key') or (item or {}).get('bvid') or '')


def _title_of(item):
    return str((item or {}).get('title') or (item or {}).get('key') or '')


def _read_json_file(path):
    try:
        if path and os.path.isfile(path):
            with io.open(path, 'r', encoding='utf-8') as f:
                d = json.load(f)
            return d if isinstance(d, dict) else None
    except Exception:
        pass
    return None


def _write_json_atomic(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = '%s.tmp.%d' % (path, os.getpid())
    with io.open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def _cfg_path():
    return os.path.join(_lyr().LYRIC_DIR, 'smart_lyric_cfg.json')


def _sanitize_cfg(d, base=None):
    out = dict(DEFAULT_CFG if base is None else base)
    if not isinstance(d, dict):
        return out
    b = str(d.get('budget') or '').strip().lower()
    if b in BUDGETS:
        out['budget'] = b
    for k in ('auto_pregen', 'auto_align_on_play'):
        if k in d and isinstance(d[k], (bool, int)):
            out[k] = bool(d[k])
    if 'max_cache_mb' in d and isinstance(d['max_cache_mb'], (int, float)) and not isinstance(d['max_cache_mb'], bool):
        try:
            v = float(d['max_cache_mb'])
            if math.isfinite(v):
                out['max_cache_mb'] = int(round(max(50.0, min(50000.0, v))))
        except Exception:
            pass
    return out


def get_cfg():
    """读取持久化性能预算配置（每次读盘以便跨进程同步，缺失或损坏时安全回退默认值）。"""
    d = _read_json_file(_cfg_path())
    return _sanitize_cfg(d or {})


def set_cfg(d):
    """校验白名单字段后原子写入配置；用户主动调低缓存上限时只清理最旧的非保护歌词缓存。"""
    old = get_cfg()
    new = _sanitize_cfg(d or {}, base=old)
    with _CFG_LOCK:
        _write_json_atomic(_cfg_path(), new)
    if 'max_cache_mb' in (d or {}) and new['max_cache_mb'] < old['max_cache_mb']:
        try:
            _enforce_cache_limit(new['max_cache_mb'])
        except Exception:
            pass
    return dict(new)


def _official_cache_files():
    """只统计正式歌词缓存 <key>.json（排除 .local_asr.json 等中间缓存与本配置文件）。"""
    lyr_dir = _lyr().LYRIC_DIR
    out = []
    try:
        for fn in os.listdir(lyr_dir):
            if not fn.endswith('.json') or fn == 'smart_lyric_cfg.json' or '.' in fn[:-5]:
                continue
            p = os.path.join(lyr_dir, fn)
            if os.path.isfile(p):
                try:
                    st = os.stat(p)
                    out.append((p, st.st_size, st.st_mtime))
                except Exception:
                    pass
    except Exception:
        pass
    return out


def _enforce_cache_limit(max_mb):
    files = _official_cache_files()
    cap = float(max_mb) * 1024 * 1024
    total = sum(x[1] for x in files)
    if total <= cap:
        return 0
    lyrmod = _lyr()
    now = time.time()
    removable = []
    for p, sz, mt in files:
        if now - mt < 600:
            continue
        d = _read_json_file(p) or {}
        if d.get('manual_aligned') or d.get('smart_verified'):
            continue
        removable.append((mt, p, sz, os.path.basename(p)[:-5]))
    removable.sort(key=lambda x: x[0])
    removed = 0
    for _mt, p, sz, safe_k in removable:
        if total <= cap:
            break
        try:
            os.remove(p)
            total -= sz
            removed += 1
            with lyrmod._LOCK:
                for mk in list(lyrmod._MEM.keys()):
                    if _safe_key(mk) == safe_k:
                        lyrmod._MEM.pop(mk, None)
        except Exception:
            pass
    return removed


def get_stats():
    files = _official_cache_files()
    cache_count = len(files)
    cache_mb = round(sum(x[1] for x in files) / (1024.0 * 1024.0), 2)
    try:
        gs = dict(_ml().gpu_guard_status() or {})
    except Exception:
        gs = {'enabled': True, 'max_concurrent': 1, 'active_task': None}
    active_manual = ''
    running_keys = []
    with _LOCK:
        for k, info in list(_RUNNING.items()):
            _pri = 0 if info.get('manual') else (1 if info.get('foreground') else 2)
            running_keys.append((_pri, float(info.get('started') or 0), k))
        running_keys.sort()
        rks = [x[2] for x in running_keys]
        for k in list(_MANUAL_RUNNING.keys()):
            st = _STATUS.get(k) or {}
            active_manual = str(st.get('stage') or st.get('name') or k)
            break
    if not active_manual:
        active_manual = str(gs.get('active_task') or '')
    return {
        'active_task': active_manual,
        'running_keys': rks,
        'cache_count': int(cache_count),
        'cache_mb': float(cache_mb),
        'gpu_guard': gs,
    }


def get_cfg_payload():
    return {'ok': True, 'cfg': get_cfg(), 'stats': get_stats()}


# ---------------------------------------------------------------------------
# 文本归一化与相似度（假名统一、简繁统一，展示文字保持原文不变）
# ---------------------------------------------------------------------------
def _norm_match(s):
    """面向匹配的归一化：NFKC、小写、繁转简、片假名转平假名、仅保留字母数字（含汉字假名）。"""
    s = unicodedata.normalize('NFKC', str(s or '')).lower()
    try:
        t2s = _lyr()._s2t_maps()[1]
        if t2s:
            s = ''.join(t2s.get(ch, ch) for ch in s)
    except Exception:
        pass
    out = []
    for ch in s:
        o = ord(ch)
        if 0x30A1 <= o <= 0x30F6:
            ch = chr(o - 0x60)
        elif ch == 'ー':
            continue
        if ch.isalnum():
            out.append(ch)
    return ''.join(out)


def _count_scripts(s):
    s = str(s or '')
    kana = len(re.findall(r'[\u3040-\u30ff]', s))
    han = len(re.findall(r'[\u4e00-\u9fff]', s))
    hangul = len(re.findall(r'[\uac00-\ud7af]', s))
    lat = len(re.findall(r'[A-Za-z]', s))
    return kana, han, hangul, lat


def _text_match(a, b):
    """返回 (匹配分, 命中字符数, 相对 a 的覆盖率)；兼容半句、整句合并与少量同音误识。"""
    la, lb = len(a), len(b)
    if not la or not lb:
        return 0.0, 0, 0.0
    if a == b:
        return 1.0, la, 1.0
    if a in b or b in a:
        m = min(la, lb)
    else:
        sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
        m = sum(bl.size for bl in sm.get_matching_blocks() if bl.size > 0)
    ratio = 2.0 * m / float(la + lb)
    cov_a = m / float(la)
    cov_min = m / float(min(la, lb))
    sc = max(ratio, 0.55 * cov_min + 0.45 * ratio, (0.85 * cov_a + 0.05) if cov_a >= 0.70 else 0.0)
    return min(1.0, sc), m, cov_a


def _is_stock_asr_text(txt):
    s = str(txt or '').strip()
    if not s or _STOCK_ASR_RE.match(s) or _MUSIC_ONLY_RE.match(s):
        return True
    if re.fullmatch(r"(?i)\s*(?:i['’]m|i\s+am)\s+sorry[\s.,!…~～]*(?:(?:i['’]m|i\s+am)\s+sorry[\s.,!…~～]*)*", s):
        return True
    return False


def _clean_asr_lines_local(raw_lines, lang=''):
    """清洗 ASR 行：去信用行、纯音乐占位、Whisper 片尾客套幻听与相邻复读，保留 [t, text, end]。"""
    lyrmod = _lyr()
    out = []
    thanks_positions = []
    for x in (raw_lines or []):
        if isinstance(x, dict):
            t0, txt = x.get('t', x.get('start', 0)), x.get('text', '')
            t1 = x.get('end', 0)
        elif isinstance(x, (list, tuple)) and len(x) >= 2:
            t0 = x[0]
            txt = x[1]
            t1 = x[2] if len(x) >= 3 else 0
        else:
            continue
        try:
            t0 = float(t0 or 0)
            t1 = float(t1 or 0)
        except Exception:
            continue
        txt = re.sub(r'\s+', ' ', str(txt or '')).strip()
        if not txt or _is_stock_asr_text(txt):
            continue
        try:
            if lyrmod._is_credit_any(txt):
                continue
        except Exception:
            pass
        # W16-L：并计入西里尔/希腊等字母，否则俄语等外语 ASR 行会被误判“字母<2”整段丢弃
        letters = len(re.findall(r'[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7afA-Za-z\u0400-\u04ff\u0370-\u03ff]', txt))
        if letters < 2:
            continue
        nm = _norm_match(txt)
        if not nm:
            continue
        if re.fullmatch(r'thankyou(?:foryou)?', nm):
            thanks_positions.append(len(out))
        end_v = t1 if t1 > t0 + 0.05 else round(t0 + max(1.2, len(nm) * 0.28), 2)
        if out and nm == _norm_match(out[-1][1]) and t0 - float(out[-1][0]) < 2.0:
            # 极短间隔内完全相同的识别行视为重复帧；长间隔重复副歌保留
            if t0 - float(out[-1][2]) < 0.6:
                out[-1][2] = max(float(out[-1][2]), round(end_v, 2))
                continue
        if out and t0 < float(out[-1][0]) + 0.12:
            t0 = round(float(out[-1][0]) + 0.2, 2)
            end_v = max(t0 + 0.5, end_v)
        out.append([round(max(0.0, t0), 2), txt, round(end_v, 2)])
    # 孤立的 Thank you 幻听在纯音乐间奏里经常出现，重复出现或前后有大段空档时剔除
    if thanks_positions and (len(thanks_positions) >= 2 or len(out) <= 3):
        drop = set(thanks_positions)
        out = [x for i, x in enumerate(out) if i not in drop]
    # W18-L：过长/混排 ASR 合并句自动重新断句（如把整段日文+英文挤在一句里），并剔除两侧都是长静音的孤立短幻听
    split_out = []
    for x in out:
        split_out.extend(_split_long_asr_line(x[0], x[1], x[2]))
    out = split_out
    if len(out) >= 2:
        kept = []
        for i, x in enumerate(out):
            if _ASR_FILLER_RE.match(str(x[1] or '').strip()):
                prev_gap = (float(x[0]) - float(out[i - 1][2])) if i > 0 else 999.0
                next_gap = (float(out[i + 1][0]) - float(x[2])) if i + 1 < len(out) else 999.0
                if prev_gap >= 6.0 and next_gap >= 6.0:
                    continue
            kept.append(x)
        out = kept
    return out


def _clean_lrc_lines(lines, item=None):
    lyrmod = _lyr()
    ls = lyrmod._ne_real_lines(lines or [])
    ls = lyrmod._clean_credit_lines(ls) or ls
    out = []
    for x in ls:
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        try:
            t = float(x[0])
        except Exception:
            continue
        txt = str(x[1] or '').strip()
        if not txt:
            continue
        try:
            if lyrmod._lw_is_credit_line(txt):
                continue
            if item is not None and lyrmod._lw_is_title_header(txt, item):
                continue
        except Exception:
            pass
        if len(_norm_match(txt)) < 2:
            continue
        out.append([round(t, 2), txt])
    return out


# ---------------------------------------------------------------------------
# 1. 视频类型智能识别
# ---------------------------------------------------------------------------
def classify_video(item, probe=None):
    """根据标题特征、分区标签、时长与可选音频探针判断视频类型（W46 细化分类）。

    返回 VideoClass（dict 子类），键含：
      video_type / video_type_label（给歌词流水线的粗分类与界面展示标签）
      category / category_label（细分类：non_music/instrumental/collection/montage/live/remix/
                                   cover/ai_music/vocaloid/original/regular_song）
      reason / title_trusted / is_generic / multi_song / needs_lyric
    """
    item = item or {}
    title = str(item.get('title') or '').strip()
    try:
        dur = float(item.get('duration') or item.get('dur') or 0)
    except Exception:
        dur = 0.0

    # 1) 通用/不可信标题：含可视化播放器字样，或去掉通用词后没有具体歌名
    gen_hit = bool(_GENERIC_TITLE_RE.search(title))
    residual = _GENERIC_STRIP_RE.sub('', title)
    residual_n = _norm_match(residual)
    if not gen_hit and (len(residual_n) <= 1 or residual.strip(' -_|—:：,，.。').lower() in _GENERIC_WORDS
                        or _norm_match(residual) in {_norm_match(w) for w in _GENERIC_WORDS}):
        gen_hit = True
    if gen_hit:
        reason = ('标题为「Windows Media Player / 可视化」等通用播放器标题，无法代表真实歌名，'
                  '禁止直接用标题曲库词；必须先以本地语音识别/听歌识曲确认音频实际唱的内容并核验歌词。')
        return VideoClass({
            'video_type': 'generic_title',
            'video_type_label': VIDEO_TYPE_LABELS['generic_title'],
            'category': 'generic_title',
            'category_label': VIDEO_TYPE_LABELS['generic_title'],
            'reason': reason,
            'title_trusted': False,
            'is_generic': True,
            'multi_song': bool(dur > 600),
            'needs_lyric': True,
        })

    # 2) W46 细分类（标题 + 分区 + 时长）
    cat_key, fine_reason = _w46_fine_category(item)
    cat_label = CATEGORY_LABELS.get(cat_key) or cat_key
    multi_song = False
    title_trusted = True
    needs_lyric = True
    if cat_key == 'non_music':
        vtype = 'non_music'
        needs_lyric = False
    elif cat_key == 'instrumental':
        vtype = 'instrumental'
        needs_lyric = False
    elif cat_key == 'collection':
        vtype = 'montage_gmv_cover'
        multi_song = True
    elif cat_key == 'montage':
        vtype = 'montage_gmv_cover'
        multi_song = bool(re.search(r'串烧|混剪|合集|大赏|多首|拼接|组曲|メドレー|medley|盘点', title, re.I) or dur > 420)
    elif cat_key in ('live', 'remix'):
        vtype = 'edited_version'
    else:
        vtype = 'regular_song'
        multi_song = bool(dur > 420)

    # 兼容旧 reason 说明：细分说明直接作为 reason 展示
    reason = fine_reason
    if cat_key == 'montage':
        reason = ('标题含混剪/二创/串烧特征，歌词可能改词、漏段或来自多首歌；'
                  '采用多候选原词与全曲人声听写逐句混合拼接，时间戳直接贴真实唱出的句子。')
    elif cat_key in ('live', 'remix'):
        reason = ('%s；原曲 LRC 时间轴可能存在整体变速比例或加长偏移，且部分原句被剪掉或重排；'
                  '先做线性倍率+偏移最小二乘拟合，再逐句独立人声吸附并剔除未唱句。' % fine_reason)
    return VideoClass({
        'video_type': vtype,
        'video_type_label': cat_label,
        'category': cat_key,
        'category_label': cat_label,
        'reason': reason,
        'title_trusted': title_trusted,
        'is_generic': False,
        'multi_song': multi_song,
        'needs_lyric': needs_lyric,
    })


def _slice_asr(asr_data, lo_t, hi_t):
    asr_data = asr_data or {}
    lines = []
    for x in (asr_data.get('lines') or []):
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            try:
                t = float(x[0])
            except Exception:
                continue
            if lo_t <= t < hi_t:
                lines.append(list(x))
    chars = []
    for c in (asr_data.get('chars') or []):
        if isinstance(c, (list, tuple)) and len(c) >= 2:
            try:
                ct = float(c[1])
            except Exception:
                continue
            if lo_t <= ct < hi_t:
                chars.append(list(c))
    out = dict(asr_data)
    out['lines'] = lines
    out['chars'] = chars
    return out


def _synthesize_chars_from_lines(lines):
    """把只有起止时间的字幕/ASR 行展开为逐字时间戳（用于逐字对齐；不做文字改写）。"""
    chars = []
    for x in (lines or []):
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        try:
            t0 = float(x[0])
            txt = str(x[1] or '').strip()
            t1 = float(x[2]) if len(x) >= 3 and x[2] else t0 + max(1.2, len(txt) * 0.2)
        except Exception:
            continue
        if not txt:
            continue
        if t1 <= t0 + 0.05:
            t1 = t0 + max(1.0, len(txt) * 0.18)
        n = len(txt)
        step = (t1 - t0) / float(n)
        for i, ch in enumerate(txt):
            if ch.strip():
                chars.append([ch.lower(), round(t0 + i * step, 3), round(t0 + (i + 1) * step, 3)])
    return chars


def _read_platform_subtitle(item):
    """W18-L：只读已缓存的平台原片字幕/云字幕（<key>.bcut.json），不触发生成、不联网。

    串烧/混剪/合集场景下平台原片字幕往往比本机 Whisper 更准且断句更自然（AI 语音转文字 vs 平台同源识别），
    优先作为文本观测来源；无缓存时返回 None 保持原流程。
    """
    key = _item_key(item)
    if not key:
        return None
    lyrmod = _lyr()
    for suf in ('.bcut.json',):
        p = os.path.join(lyrmod.LYRIC_DIR, _safe_key(key) + suf)
        d = _read_json_file(p)
        if not isinstance(d, dict) or not d.get('lines') or len(d.get('lines') or []) < 4:
            continue
        if d.get('ok') is False:
            continue
        rows = []
        for x in (d.get('lines') or []):
            if not isinstance(x, (list, tuple)) or len(x) < 2:
                continue
            try:
                t0 = float(x[0])
                txt = str(x[1] or '').strip()
                t1 = float(x[2]) if len(x) >= 3 and x[2] else 0.0
            except Exception:
                continue
            if txt:
                rows.append([t0, txt, t1])
        if len(rows) >= 4:
            rows.sort(key=lambda z: z[0])
            return {'lines': rows, 'lang': str(d.get('lang') or ''),
                    'dur': float(d.get('dur') or d.get('transcribed_dur') or 0), 'source': 'bcut'}
    return None


def _first_vocal_probe(asr_clean_data, full_asr, max_sec_field=0, dur=0.0):
    """构造用于候选核验的开头探针窗口。

    W18-L：原来固定只取前 62s；若歌曲前奏/片头较长（第一句人声在 62s 之后）或前 62s 只有
    Whisper 幻听短句，核验探针几乎为空，正确标题候选会被误否决。这里在「完整识别」场景下
    若前 62s 有效唱句不足 4 句，则向后延展到累计约 10 句人声（上限 180s）。分段识别仍按原上限。
    """
    if max_sec_field and float(max_sec_field) > 0:
        return _slice_asr(asr_clean_data, 0.0, max(30.0, min(62.0, float(max_sec_field))))
    end = 62.0
    try:
        rows = []
        for x in (full_asr or []):
            if isinstance(x, (list, tuple)) and len(x) >= 2:
                try:
                    t = float(x[0])
                except Exception:
                    continue
                if len(_norm_match(x[1])) >= 3:
                    rows.append((t, x))
        rows.sort(key=lambda z: z[0])
        inside = [r for r in rows if r[0] <= end]
        if len(inside) < 4 and len(rows) > len(inside):
            idx = min(len(rows) - 1, max(7, len(inside) + 6))
            want = float(rows[idx][0]) + 2.0
            cap = min(float(dur), 180.0) if dur and float(dur) > 0 else 180.0
            end = max(end, min(want, max(62.0, cap)))
    except Exception:
        pass
    return _slice_asr(asr_clean_data, 0.0, max(30.0, end))


def verify_candidate_with_audio(item, cand_lines, probe_asr):
    """核验候选 LRC 是否真的是当前音频里唱的歌。

    方法：
    - 脚本冲突硬拒绝：ASR 为日语含假名而候选为纯中文/韩文，或 ASR 为纯中文而候选主要为日文假名。
    - 以 probe_asr 实际识别出的每个唱句为基准，在候选 LRC（含相邻两行合并窗口）里找最佳部分重合；
      避免长视频只唱到前 50 秒而误用全 LRC 行数做分母。
    - 通过条件：至少 2 句有实质重合且总字符重合率 >= 0.22（并有一定句命中率），或高字符重合的局部窗口匹配。
    """
    if isinstance(cand_lines, dict):
        cand_lines = cand_lines.get('lines') or []
    clean_lrc = _clean_lrc_lines(cand_lines, item)
    c_text_all = ' '.join(x[1] for x in clean_lrc)

    probe_lang = ''
    raw_probe_lines = []
    sample_text = ''
    if isinstance(probe_asr, dict):
        probe_lang = str(probe_asr.get('lang') or probe_asr.get('asr_lang') or '').lower()
        raw_probe_lines = probe_asr.get('lines') or []
        sample_text = str(probe_asr.get('sample_text') or '')
        if not raw_probe_lines and sample_text:
            raw_probe_lines = [[0.0, sample_text, float(probe_asr.get('max_sec') or 32)]]
    elif isinstance(probe_asr, str):
        probe_lang = ''
        raw_probe_lines = [[0.0, probe_asr, 30.0]]
    elif isinstance(probe_asr, (list, tuple)):
        raw_probe_lines = list(probe_asr)

    probe_lines = _clean_asr_lines_local(raw_probe_lines, probe_lang)
    # 只取探针前 60 秒内的有效人声段（最多 20 段），保证核验聚焦开头唱词
    asr_valid = []
    t_base_probe = float(probe_lines[0][0]) if probe_lines else 0.0
    for x in probe_lines:
        nx = _norm_match(x[1])
        if len(nx) >= 3 and (float(x[0]) - t_base_probe) <= 62.0:
            asr_valid.append((nx, x[1]))
        if len(asr_valid) >= 20:
            break
    if len(asr_valid) < 2 or sum(len(a) for a, _ in asr_valid) < 12:
        return VerifyResult({
            'ok': False, 'inconclusive': True, 'score': 0.0, 'char_cov': 0.0,
            'hit_count': 0, 'asr_count': len(asr_valid), 'hit_ratio': 0.0,
            'lang_conflict': False, 'asr_lang': probe_lang,
            'reason': '音频识别有效唱词片段不足，无法证明候选歌词与音频相符',
        })
    if not clean_lrc:
        return VerifyResult({
            'ok': False, 'inconclusive': False, 'score': 0.0, 'char_cov': 0.0,
            'hit_count': 0, 'asr_count': len(asr_valid), 'hit_ratio': 0.0,
            'lang_conflict': False, 'asr_lang': probe_lang,
            'reason': '候选歌词为空或无有效唱词行',
        })
    try:
        _vb_sl = _lyr()._candidate_script_version_block(item, clean_lrc, str((probe_asr or {}).get('match') if isinstance(probe_asr, dict) else ''))
    except Exception:
        _vb_sl = ''
    if _vb_sl:
        return VerifyResult({
            'ok': False, 'inconclusive': False, 'score': 0.0, 'char_cov': 0.0,
            'hit_count': 0, 'asr_count': len(asr_valid), 'hit_ratio': 0.0,
            'lang_conflict': True, 'asr_lang': probe_lang, 'reason': _vb_sl,
        })

    c_kana, c_han, c_hangul, c_lat = _count_scripts(c_text_all)
    p_all = ' '.join(t for _, t in asr_valid)
    p_kana, p_han, p_hangul, p_lat = _count_scripts(p_all)
    if not probe_lang:
        if p_kana >= 4:
            probe_lang = 'ja'
        elif p_han >= 12 and p_kana == 0:
            probe_lang = 'zh'
        elif p_lat >= 20 and p_kana + p_han < 6:
            probe_lang = 'en'

    lang_conflict = False
    conflict_reason = ''
    try:
        _zh_hint_sl = (_lyr()._title_lang_hint(item) == 'zh')
        _p_probe = probe_asr.get('p') or probe_asr.get('lang_prob') if isinstance(probe_asr, dict) else None
    except Exception:
        _zh_hint_sl, _p_probe = False, None
    if (probe_lang == 'ja' or (p_kana >= 6 and p_kana >= max(4, int(p_han * 0.35)))):
        # 中文歌名（如《精卫》）即使前奏探针误判日语也不一票否决中文候选；仅高置信日语且有足够假名才判冲突
        if (not _zh_hint_sl or (_p_probe is not None and float(_p_probe) >= 0.88)) and p_kana >= 6:
            if c_kana <= 2 and (c_han + c_hangul) >= 10 and c_lat < (c_han + c_hangul) * 0.5:
                lang_conflict = True
                conflict_reason = '音频为日语人声（含假名），候选歌词却是不含假名的中文/韩文词'
    if not lang_conflict and (probe_lang == 'zh' or (p_han >= 15 and p_kana == 0)):
        if c_kana >= 8 and c_kana >= (c_han + c_kana) * 0.25:
            lang_conflict = True
            conflict_reason = '音频为中文人声，候选歌词却以日文假名为主'
    # 中文人声误配英文歌 / 英文人声误配中文歌（带置信度/器乐前奏守卫）
    if not lang_conflict:
        try:
            # asr_valid 是 (归一化文本, 原文) 二元组，语种核验需要 [t, 文本] 形态，必须传带时间戳的 probe_lines
            _sm, _sm_reason = lyrics_script_mismatch(clean_lrc, probe_lines, item=item, probe=probe_asr)
            if _sm:
                lang_conflict = True
                conflict_reason = _sm_reason
        except Exception:
            pass
    if lang_conflict:
        return VerifyResult({
            'ok': False, 'inconclusive': False, 'score': 0.0, 'char_cov': 0.0,
            'hit_count': 0, 'asr_count': len(asr_valid), 'hit_ratio': 0.0,
            'lang_conflict': True, 'asr_lang': probe_lang,
            'reason': conflict_reason + '，判定错配拒用',
        })

    cn_list = [_norm_match(x[1]) for x in clean_lrc]
    # 候选匹配单元：单行 + 相邻两行合并（兼容 LRC 断句与 ASR 断句不同）
    units = []
    for i, cn in enumerate(cn_list):
        if cn:
            units.append(cn)
        if i + 1 < len(cn_list) and cn and cn_list[i + 1]:
            units.append(cn + cn_list[i + 1])

    per_asr = []
    for an, raw_t in asr_valid:
        best_m, best_cov, best_sc = 0, 0.0, 0.0
        for un in units:
            la, lu = len(an), len(un)
            if not lu or min(la, lu) / float(max(la, lu)) < 0.16:
                continue
            sc, m, cov = _text_match(an, un)
            if cov > best_cov or (cov == best_cov and sc > best_sc):
                best_cov, best_sc, best_m = cov, sc, m
        is_hit = (best_cov >= 0.45 and best_m >= 3) or (best_m >= 4 and best_cov >= 0.40)
        per_asr.append((is_hit, best_m, best_cov, len(an)))

    hit_cnt = sum(1 for x in per_asr if x[0])
    asr_n = len(per_asr)
    total_chars = sum(x[3] for x in per_asr) or 1
    matched_chars = sum(min(x[1], x[3]) for x in per_asr if x[0] or x[2] >= 0.2)
    # 命中句字符重合与总字符重合兼顾，取较稳健值
    char_cov_hits = sum(x[1] for x in per_asr if x[0]) / float(total_chars)
    char_cov = max(char_cov_hits, min(1.0, matched_chars / float(total_chars)) * 0.9)
    asr_hit_ratio = hit_cnt / float(asr_n)

    # 候选侧局部连续窗口命中率（允许音频从副歌或中段开始唱）
    w = min(len(cn_list), max(4, asr_n))
    best_win_hit = 0.0
    if cn_list:
        max_start = min(len(cn_list), 80)
        for st in range(max_start):
            seg = [c for c in cn_list[st:st + w] if c]
            if not seg:
                continue
            h = 0
            for cn in seg:
                ok_one = False
                for an, _t in asr_valid:
                    sc, m, cov = _text_match(cn, an)
                    if (cov >= 0.45 and m >= 3) or sc >= 0.62:
                        ok_one = True
                        break
                if ok_one:
                    h += 1
            best_win_hit = max(best_win_hit, h / float(len(seg)))

    ok = False
    # 实测校准：英文单词混入日文 ASR 容易与英文错歌凑出 2~3 处局部重合，因此要求足够的句命中比例与重合量
    if hit_cnt >= 4 and char_cov >= 0.26 and asr_hit_ratio >= 0.35:
        ok = True
    elif hit_cnt >= 3 and char_cov >= 0.36 and asr_hit_ratio >= 0.30 and best_win_hit >= 0.35:
        ok = True
    elif len(asr_valid) <= 5 and hit_cnt >= 2 and char_cov >= 0.42 and asr_hit_ratio >= 0.45:
        ok = True

    reason = ('音频核验通过：%d/%d 句识别唱词在候选原词中找到对应，字符重合率 %.0f%%'
              % (hit_cnt, asr_n, char_cov * 100)) if ok else (
        '音频核验未通过：仅 %d/%d 句有重合，字符重合率 %.0f%%（候选与音频不像同一首歌）'
        % (hit_cnt, asr_n, char_cov * 100))
    return VerifyResult({
        'ok': bool(ok),
        'inconclusive': False,
        'score': round(char_cov, 3),
        'char_cov': round(char_cov, 3),
        'hit_count': int(hit_cnt),
        'asr_count': int(asr_n),
        'hit_ratio': round(asr_hit_ratio, 3),
        'cand_local_hit': round(best_win_hit, 3),
        'lang_conflict': False,
        'asr_lang': probe_lang,
        'reason': reason,
    })


# ---------------------------------------------------------------------------
# 3. 纯 Python 最小二乘拟合与逐字人声寻址
# ---------------------------------------------------------------------------
def _median(vals):
    vs = sorted(vals)
    n = len(vs)
    if not n:
        return 0.0
    m = n // 2
    return vs[m] if n % 2 else (vs[m - 1] + vs[m]) / 2.0


def _ols(points):
    n = len(points)
    if n < 2:
        return 1.0, (points[0][1] - points[0][0]) if points else 0.0
    mx = sum(x for x, _ in points) / float(n)
    my = sum(y for _, y in points) / float(n)
    sxx = sum((x - mx) * (x - mx) for x, _ in points)
    sxy = sum((x - mx) * (y - my) for x, y in points)
    if sxx < 1e-8:
        return 1.0, my - mx
    s = sxy / sxx
    return s, my - s * mx


def fit_linear_transform(pairs):
    """纯 Python 线性最小二乘拟合 y = scale * x + shift（Theil-Sen 初值 + 残差剔除 + OLS 精修）。

    输入 [(lrc_t, asr_t), ...]，返回 (scale, shift)。对合成比例变速与偏移可精确还原。
    """
    pts = []
    for p in (pairs or []):
        try:
            x, y = float(p[0]), float(p[1])
            if math.isfinite(x) and math.isfinite(y):
                pts.append((x, y))
        except Exception:
            continue
    n = len(pts)
    if n == 0:
        return 1.0, 0.0
    if n == 1:
        return 1.0, pts[0][1] - pts[0][0]

    # Theil-Sen 中位数斜率初值，抗离群点
    idxs = list(range(n))
    if n > 36:
        idxs = sorted(set(int(round(i * (n - 1) / 35.0)) for i in range(36)))
    slopes = []
    for ii in range(len(idxs)):
        for jj in range(ii + 1, len(idxs)):
            i, j = idxs[ii], idxs[jj]
            dx = pts[j][0] - pts[i][0]
            if abs(dx) > 0.5:
                slopes.append((pts[j][1] - pts[i][1]) / dx)
    s = _median(slopes) if slopes else 1.0
    b = _median([y - s * x for x, y in pts])

    cur = pts
    for rnd in range(4):
        res = [y - (s * x + b) for x, y in cur]
        mr = _median(res)
        mad = _median([abs(r - mr) for r in res])
        tol = max(0.35 if rnd >= 2 else 0.8, 3.0 * 1.4826 * mad)
        nxt = [p for p in cur if abs((p[1] - (s * p[0] + b)) - mr) <= tol]
        if len(nxt) >= 2:
            cur = nxt
        s, b = _ols(cur)
    return float(s), float(b)


class _CharIndex:
    """逐字归一化序列 + 双字索引，用于在整段音频字符流里做局部或全局窗口寻址。"""

    def __init__(self, asr_data):
        self.ch = []
        self.t0 = []
        self.t1 = []
        raw_chars = (asr_data or {}).get('chars') or []
        if len(raw_chars) >= 10:
            for c in raw_chars:
                if not isinstance(c, (list, tuple)) or len(c) < 2:
                    continue
                cs = _norm_match(c[0])
                if not cs:
                    continue
                try:
                    a = float(c[1])
                    b = float(c[2]) if len(c) >= 3 else a + 0.15
                except Exception:
                    continue
                for k, sub in enumerate(cs):
                    self.ch.append(sub)
                    self.t0.append(a)
                    self.t1.append(max(a + 0.02, b))
        if len(self.ch) < 10:
            # 无逐字数据时按句内线性均分兜底（合成测试与段级缓存仍可精确拟合与对轴）
            self.ch, self.t0, self.t1 = [], [], []
            for ln in ((asr_data or {}).get('lines') or []):
                if not isinstance(ln, (list, tuple)) or len(ln) < 2:
                    continue
                ns = _norm_match(ln[1])
                if not ns:
                    continue
                try:
                    a = float(ln[0])
                    b = float(ln[2]) if len(ln) >= 3 and ln[2] else a + max(1.2, len(ns) * 0.28)
                except Exception:
                    continue
                b = max(a + 0.3, b)
                step = (b - a) / float(len(ns))
                for k, sub in enumerate(ns):
                    self.ch.append(sub)
                    self.t0.append(a + k * step)
                    self.t1.append(a + (k + 1) * step)
        self.m = len(self.ch)
        self.bg = {}
        for i in range(max(0, self.m - 1)):
            key = self.ch[i] + self.ch[i + 1]
            arr = self.bg.get(key)
            if arr is None:
                self.bg[key] = [i]
            elif len(arr) < 160:
                arr.append(i)

    def search(self, lt, lo_t=None, hi_t=None, est_t=None, max_cands=12):
        n = len(lt)
        if n < 2 or self.m < 4:
            return []
        votes = {}

        def add_pos(p0, w=1):
            if p0 < 0 or p0 >= self.m - 1:
                return
            t = self.t0[p0]
            if lo_t is not None and t < lo_t - 3.0:
                return
            if hi_t is not None and t > hi_t + 3.0:
                return
            votes[p0] = votes.get(p0, 0) + w

        k_cnt = min(6, max(1, n - 1))
        ks = sorted(set(int(round(k * (n - 2) / max(1, k_cnt - 1))) for k in range(k_cnt))) if n >= 3 else [0]
        for k in ks:
            if k < 0 or k + 1 >= n:
                continue
            for p in self.bg.get(lt[k:k + 2], ()):
                add_pos(p - k, 1)

        if est_t is not None:
            pe = bisect.bisect_left(self.t0, est_t)
            for d in range(-max(4, n), max(5, n)):
                p0 = pe + d
                if 0 <= p0 < self.m - 1 and (lo_t is None or self.t0[p0] >= lo_t - 4.0) and (hi_t is None or self.t0[p0] <= hi_t + 4.0):
                    if p0 not in votes:
                        votes[p0] = 0

        # 当双字都未命中时（例如识别错字较多），在估算窗口里均匀取样仍做字符级复核
        if not votes and lo_t is not None and hi_t is not None and hi_t > lo_t:
            a = bisect.bisect_left(self.t0, lo_t)
            b = bisect.bisect_right(self.t0, hi_t)
            for idx in range(a, b, max(1, (b - a) // 14)):
                add_pos(idx, 0)

        if not votes:
            return []
        top_p = sorted(votes.items(), key=lambda kv: (-kv[1], kv[0]))[:max(10, max_cands)]
        cand_pos = set()
        for p0, _v in top_p:
            for d in (-2, -1, 0, 1, 2):
                q = p0 + d
                if 0 <= q < self.m - 1 and (lo_t is None or self.t0[q] >= lo_t - 3.5) and (hi_t is None or self.t0[q] <= hi_t + 3.5):
                    cand_pos.add(q)

        results = []
        for p in cand_pos:
            end_idx = min(self.m, p + n + 5)
            win = ''.join(self.ch[p:end_idx])
            sm = difflib.SequenceMatcher(None, lt, win, autojunk=False)
            blocks = [bl for bl in sm.get_matching_blocks() if bl.size > 0 and bl.a < n]
            if not blocks:
                continue
            matched = sum(min(bl.size, n - bl.a) for bl in blocks)
            cov = matched / float(n)
            seq_r = sm.ratio()
            sc = 0.68 * cov + 0.32 * seq_r
            on_p = p
            for bl in blocks:
                if bl.size >= 2 and bl.a <= max(2, n // 5):
                    on_p = p + bl.b
                    break
            else:
                for bl in blocks:
                    if bl.size >= 1 and bl.a <= 1:
                        on_p = p + bl.b
                        break
            last_end = p + min(n, max(bl.a + bl.size for bl in blocks))
            last_end = min(self.m - 1, max(on_p, last_end))
            results.append((sc, cov, self.t0[on_p], self.t1[last_end]))
        results.sort(key=lambda x: -x[0])
        out = []
        for r in results:
            if all(abs(r[2] - o[2]) > 0.7 for o in out):
                out.append(r)
            if len(out) >= max_cands:
                break
        return out


def _span_conflicts(spans, t0, t1):
    dur = max(0.6, t1 - t0)
    for a, b in spans:
        ov = min(b, t1) - max(a, t0)
        if ov > 1.0 and ov > 0.62 * min(dur, max(0.6, b - a)):
            return True
    return False


def _fit_from_anchor_choices(anchor_choices):
    """anchor_choices: [(l_t, [(a_t, score, t_end), ...]), ...] -> 线性拟合与单调内点集合。"""
    initial = [(l, cs[0][0]) for l, cs in anchor_choices if cs]
    if len(initial) < 2:
        b0 = (initial[0][1] - initial[0][0]) if initial else 0.0
        return 1.0, b0, {}, len(initial), 0.0
    s, b = fit_linear_transform(initial)

    # 副歌重复时单行「最佳候选」可能指向不同遍副歌，先用候选锚点对做全局一致性投票找主模式
    indexed = [(i, l, cs) for i, (l, cs) in enumerate(anchor_choices) if cs]
    hyps = []
    span_l = max(20.0, (indexed[-1][1] - indexed[0][1]) if len(indexed) >= 2 else 20.0)
    step = max(1, len(indexed) // 26)
    left_idx = indexed[::step][:26]
    right_idx = indexed[::step][:26]
    for i1, l1, cs1 in left_idx:
        for i2, l2, cs2 in right_idx:
            if l2 - l1 < max(8.0, span_l * 0.12):
                continue
            for c1 in cs1[:2]:
                for c2 in cs2[:2]:
                    s0 = (c2[0] - c1[0]) / (l2 - l1)
                    if 0.5 <= s0 <= 2.0:
                        b0 = c1[0] - s0 * l1
                        hyps.append((s0, b0))
    if len(hyps) > 260:
        hyps = [hyps[int(k * len(hyps) / 260.0)] for k in range(260)]
    best_h = None
    best_h_score = -1.0
    for s0, b0 in hyps:
        sc_sum = 0.0
        cnt = 0
        for _idx, l, cs in indexed:
            near = [c[1] for c in cs if abs(c[0] - (s0 * l + b0)) <= 3.0]
            if near:
                sc_sum += max(near)
                cnt += 1
        # 支持句数优先，辅以匹配置信总分
        val = cnt * 2.0 + sc_sum
        if cnt >= 3 and val > best_h_score:
            best_h_score = val
            best_h = (s0, b0)
    if best_h is not None:
        s, b = best_h
    chosen = []
    tol = 4.5
    for rnd, tol in enumerate((4.5, 3.0, 2.2)):
        chosen = []
        for l, cs in anchor_choices:
            in_cs = [c for c in cs if abs(c[0] - (s * l + b)) <= tol]
            if in_cs:
                bc = max(in_cs, key=lambda c: c[1] - 0.03 * abs(c[0] - (s * l + b)))
                chosen.append((l, bc[0], bc[1], bc[2]))
        if len(chosen) >= 3:
            s, b = fit_linear_transform([(x[0], x[1]) for x in chosen])
    if not (0.4 <= s <= 2.2):
        s = 1.0
    # 比例非常接近 1 或纯平移残差不劣于缩放时，固定 scale=1 防止微调漂移
    if chosen:
        b_pure = _median([y - x for x, y, _sc, _e in [(c[0], c[1], c[2], c[3]) for c in chosen]])
        res_lin = _median([abs(y - (s * x + b)) for x, y, _sc, _e in chosen])
        res_pure = _median([abs(y - (x + b_pure)) for x, y, _sc, _e in chosen])
        if abs(s - 1.0) < 0.022 or (abs(s - 1.0) < 0.06 and res_pure <= res_lin + 0.25):
            s = 1.0
            b = b_pure
    res = [abs(y - (s * x + b)) for x, y, _sc, _e in chosen] if chosen else [0.0]
    med_res = _median(res)
    tol_f = max(1.8, min(6.0, med_res * 3.0 + 1.0))
    inliers = {}
    for idx, (l, cs) in enumerate(anchor_choices):
        near = [c for c in cs if abs(c[0] - (s * l + b)) <= tol_f]
        if near:
            bc = max(near, key=lambda c: c[1] - 0.02 * abs(c[0] - (s * l + b)))
            inliers[idx] = bc
    return s, b, inliers, len(inliers), round(med_res, 3)


def align_lrc_to_audio(lrc_lines, asr_data, item, dur, drop_unmatched=False, global_reorder=False,
                       keep_interpolated=True, live=None):
    """把原曲 LRC 贴合到本曲真实人声时间轴。

    步骤：
    1. 全局文本锚点 -> 最小二乘线性拟合 scale / shift（自动修正变速与加长前奏平移）。
    2. 每句在拟合时间前紧后松窗口内用逐字 chars 吸附真实起音点；剪辑重排句允许全局寻址后按新时间重排。
    3. 过滤未被唱到/找不到人声对应的句子（drop_unmatched 时严格剔除），或仅在高置信锚点之间插值补齐。
    4. 按时间排序并强制严格递增，清理时间过近的重叠行。

    live=True（或 item/match 命中现场版特征时自动启用）现场版严格重锚：
    - 禁用「线性拟合时间兜底保留未确认句(fit)」（现场版前奏/串场/延长间奏/变速会让线性估计整段错位）；
    - 仅保留「逐字人声实证确认(confirmed)」及紧邻锚点间的小间隔插值(interp，中间≤2句且跨度≤14s)；
    - 若确认句/锚点过少或结果与原版时间轴几乎一致，判为未重锚（ok=False / studio_reused=True），交上层改用本曲听写。
    """
    live_mode = bool(live) or is_live_like(item, '')
    if live is None:
        live_mode = is_live_like(item, '')
    clean = _clean_lrc_lines(lrc_lines, item)
    if not clean:
        return {'ok': False, 'lines': [], 'scale': 1.0, 'shift': 0.0, 'anchors': 0,
                'confirmed': 0, 'dropped': 0, 'note': '候选歌词无有效唱词行'}
    # W17-L：翻唱/裁剪/剪辑版——先按本曲真实人声从原词抽取实际唱到的对应句（原句原文 + 实测起音时间），
    # 未唱到的原句不再穿插塞进时间轴；证据不足（ASR 不全/听写错词）返回 None 走下方原整首对齐。
    try:
        _dur_sub = float(dur or 0) or float(_lyr()._it_dur(item) or 0)
        _asr_sub = (asr_data or {}).get('lines') if isinstance(asr_data, dict) else None
        _chars_sub = (asr_data or {}).get('chars') if isinstance(asr_data, dict) else None
        _sub_lines, _sub_info = _lyr().extract_sung_subset(clean, _asr_sub, _dur_sub, chars=_chars_sub, item=item)
        if _sub_lines is not None and _sub_info.get('applied'):
            _kept = len(_sub_lines)
            _total_s = int(_sub_info.get('total') or len(clean))
            _removed_s = int(_sub_info.get('removed') or 0)
            return {
                'ok': True, 'lines': _sub_lines, 'scale': 1.0, 'shift': 0.0, 'anchors': _kept,
                'confirmed': _kept, 'interp': 0, 'total': _total_s,
                'confirmed_ratio': round(_kept / float(max(1, _total_s)), 3),
                'asr_coverage': float(_sub_info.get('explained_ratio') or 0.0),
                'dropped': _removed_s, 'median_residual': 0.0,
                'live': bool(live), 'live_reanchored': True, 'studio_reused': False,
                'subset_extracted': True, 'subset_removed': _removed_s,
                'note': ('翻唱/裁剪/剪辑版：按本曲真实人声从原词 %d 句中抽取实际唱到的 %d 句并逐句对齐（未唱 %d 句已剔除）'
                         % (_total_s, _kept, _removed_s)),
            }
    except Exception as _e_sub:
        try:
            _ml_log_safe('subset extract err: ' + repr(_e_sub)[:100], _item_key(item))
        except Exception:
            pass
    cidx = _CharIndex(asr_data)
    if cidx.m < 20:
        return {'ok': False, 'lines': [], 'scale': 1.0, 'shift': 0.0, 'anchors': 0,
                'confirmed': 0, 'dropped': len(clean), 'note': '本地逐字人声时间戳不足，无法精确对轴'}

    anchor_choices = []
    global_cands = []
    for _oi, lt, txt, ln in [(i, x[0], x[1], _norm_match(x[1])) for i, x in enumerate(clean)]:
        if len(ln) < 3:
            anchor_choices.append((lt, []))
            global_cands.append([])
            continue
        cs = cidx.search(ln, max_cands=6)
        keep = []
        for c in cs:
            if c[0] >= 0.48 and c[1] >= 0.36:
                if all(abs(c[2] - k[0]) > 2.0 for k in keep):
                    keep.append((c[2], c[0], c[3], c[1]))
            if len(keep) >= 3:
                break
        anchor_choices.append((lt, keep))
        global_cands.append(cs)

    s, b, inliers, anchors, med_res = _fit_from_anchor_choices(anchor_choices)
    scale_show = round(s, 4)
    shift_show = round(b, 3)

    win_pre = 5.0 if s <= 1.05 else 7.0
    win_post = 8.0 if s <= 1.08 else 10.0
    records = []
    used_spans = []
    confirmed_idx = {}

    for i, x in enumerate(clean):
        l_t, txt = float(x[0]), str(x[1])
        ln = _norm_match(txt)
        t_est = l_t * s + b
        local = cidx.search(ln, lo_t=max(0.0, t_est - win_pre), hi_t=t_est + win_post,
                            est_t=t_est, max_cands=8) if ln else []
        merged = list(local)
        # 拟合内点对应的候选也纳入选择（已按 chars 精确计算）
        if i in inliers:
            ac = inliers[i]
            cand_tuple = (0.85, 0.8, ac[0], ac[2])
            merged.append(cand_tuple)
        for gc in global_cands[i]:
            if abs(gc[2] - t_est) <= win_post + win_pre:
                merged.append(gc)
        merged.sort(key=lambda c: -c[0])

        best = None
        for c in merged:
            sc, cov, t_on, t_end = c[0], c[1], c[2], c[3]
            thresh = 0.62 if len(ln) <= 4 else 0.52
            cov_th = 0.40
            if sc < thresh or cov < cov_th:
                continue
            if _span_conflicts(used_spans, t_on, max(t_on + 0.6, t_end)):
                continue
            best = (t_on, t_end)
            break

        if best is None and (global_reorder or drop_unmatched):
            # 剪辑重排段落：在整曲范围内独立寻找该句人声，允许非单调重排
            for gc in global_cands[i]:
                sc, cov, t_on, t_end = gc[0], gc[1], gc[2], gc[3]
                if sc >= 0.56 and cov >= 0.44 and not _span_conflicts(used_spans, t_on, max(t_on + 0.6, t_end)):
                    best = (t_on, t_end)
                    break

        if best is not None:
            t_on = max(0.0, best[0])
            t_end = max(t_on + 0.4, best[1])
            records.append([t_on, i, txt, 'confirmed', t_end])
            used_spans.append((t_on, t_end))
            confirmed_idx[i] = t_on
        else:
            records.append([t_est, i, txt, 'drop', t_est + 2.0])

    if keep_interpolated and not drop_unmatched:
        conf_indices = sorted(confirmed_idx.keys())
        if conf_indices:
            for r in records:
                if r[3] == 'confirmed':
                    continue
                idx = r[1]
                prev_i = max([j for j in conf_indices if j < idx], default=None)
                next_i = min([j for j in conf_indices if j > idx], default=None)
                lt_i = float(clean[idx][0])
                if prev_i is not None and next_i is not None and (next_i - prev_i) <= (2 if live_mode else 4):
                    lt_p, lt_n = float(clean[prev_i][0]), float(clean[next_i][0])
                    tp, tn = confirmed_idx[prev_i], confirmed_idx[next_i]
                    if tn - tp <= (14.0 if live_mode else 26.0) and lt_n - lt_p > 0.2:
                        frac = min(0.92, max(0.08, (lt_i - lt_p) / (lt_n - lt_p)))
                        r[0] = tp + frac * (tn - tp)
                        r[3] = 'interp'
                elif prev_i is None and next_i is not None and next_i <= (2 if live_mode else 3):
                    tf = confirmed_idx[next_i]
                    if tf - (8.0 if live_mode else 10.0) <= r[0] <= tf - 0.4:
                        r[0] = max(0.0, min(tf - 0.4, r[0]))
                        r[3] = 'interp'
                elif next_i is None and prev_i is not None and (len(clean) - 1 - prev_i) <= (2 if live_mode else 3):
                    tl = confirmed_idx[prev_i]
                    if tl + 0.4 <= r[0] <= tl + (8.0 if live_mode else 12.0):
                        r[0] = min(tl + 8.0 if live_mode else tl + 12.0, r[0])
                        r[3] = 'interp'
            # 常规整曲：首尾人声锚点跨度内的普通漏检句按线性拟合时间保留；跨度之外（如串烧另一首歌）不硬贴。
            # 现场版禁止此线性拟合兜底（前奏/串场/延长间奏/变速会让 studio 相对时间整段错位）。
            if inliers and not live_mode:
                min_ta = min(v[0] for v in inliers.values())
                max_ta = max(v[0] for v in inliers.values())
                for r in records:
                    if r[3] == 'drop' and min_ta - 5.0 <= r[0] <= max_ta + 12.0:
                        r[3] = 'fit'

    # W24 末段短语锚点救援（通用，不按歌曲特判）：线性拟合偏移/变速误差导致尾句 t_est 偏离真实末唱句 >12s 时，
    # 若本曲 ASR 在最后一个已确认锚点之后仍有未被占用的唱句（如只识别出尾词「Удачи!」对应原词尾句 …удачи），
    # 用真实 ASR 时间把尾部被 drop 的原词末句锚回来，绝不放任末唱段无字幕、也绝不靠非人声垃圾行凑时间轴。
    if confirmed_idx and asr_data and asr_data.get('lines'):
        try:
            last_ct = max(confirmed_idx.values())
            used_t_asr = list(confirmed_idx.values())
            tail_drops = [r for r in records if r[3] == 'drop' and r[1] > max(confirmed_idx.keys())]
            if tail_drops:
                rescued_cnt = 0
                last_resc_t = last_ct
                for r in tail_drops[:6]:
                    cn = _norm_match(r[2])
                    if len(cn) < 3:
                        continue
                    best_a, best_sc = None, 0.0
                    for a in (asr_data.get('lines') or []):
                        if not isinstance(a, (list, tuple)) or len(a) < 2:
                            continue
                        at = float(a[0])
                        an = _norm_match(a[1])
                        if len(an) < 3 or at < last_resc_t + 0.5:
                            continue
                        if dur and float(dur) > 0 and at > float(dur) + 2.0:
                            continue
                        if _is_stock_asr_text(str(a[1])):
                            continue
                        if _span_conflicts(used_spans, at, at + 1.5) or any(abs(at - u) < 1.5 for u in used_t_asr):
                            continue
                        import difflib as _dl_t
                        sm = _dl_t.SequenceMatcher(None, cn, an).find_longest_match(0, len(cn), 0, len(an))
                        cov_short = sm.size / float(max(1, min(len(cn), len(an))))
                        if an in cn or (sm.size >= 3 and cov_short >= 0.7):
                            sc = sm.size * (2.0 if an in cn else 1.0) + cov_short
                            if sc > best_sc:
                                best_sc, best_a = sc, (at, (float(a[2]) if len(a) >= 3 and a[2] else at + 3.0))
                    if best_a is not None:
                        r[0] = best_a[0]
                        r[4] = max(best_a[0] + 0.4, best_a[1])
                        r[3] = 'tail_rescue'
                        used_spans.append((best_a[0], r[4]))
                        used_t_asr.append(best_a[0])
                        last_resc_t = best_a[0]
                        rescued_cnt += 1
                        if rescued_cnt >= 4:
                            break
        except Exception:
            pass

    out_pairs = []
    for r in records:
        if r[3] in ('confirmed', 'tail_rescue') or (keep_interpolated and not drop_unmatched and r[3] in ('interp', 'fit')):
            out_pairs.append(r)

    out_pairs.sort(key=lambda r: (r[0], r[1]))
    lines = []
    prev_t = -10.0
    for t, _i, txt, _conf, _te in out_pairs:
        t = round(max(0.0, float(t)), 2)
        if lines and t <= prev_t:
            t = round(prev_t + 0.2, 2)
        if dur and float(dur) > 0 and t > float(dur) + 2.0:
            continue
        if lines and t - prev_t < 0.2:
            t = round(prev_t + 0.2, 2)
        if lines and _norm_match(lines[-1][1]) == _norm_match(txt) and (t - prev_t) < 1.0:
            continue
        lines.append([t, txt])
        prev_t = t

    # W24 尾段已听人声兜底（后处理最终行列表，通用）：非库存/非字幕署名的 ASR 唱段在末句歌词 +8s 之后仍有唱词，
    # 说明尾句唱词被漏排。从原词文本中找包含该 ASR 短词（如尾叹词 ‘удачи’）的原句，按真实 ASR 起音时间补在末尾。
    try:
        _asr_after = []
        for _a in ((asr_data or {}).get('lines') or []):
            if isinstance(_a, (list, tuple)) and len(_a) >= 2 and len(_norm_match(_a[1])) >= 3:
                if not _lyr()._is_stock_asr_line(str(_a[1])):
                    _asr_after.append((float(_a[0]), _norm_match(_a[1])))
        _asr_after.sort(key=lambda x: x[0])
        if lines and _asr_after:
            import difflib as _dlm
            _last_lt = float(lines[-1][0])
            _tail_v = [x for x in _asr_after if x[0] > _last_lt + 8.0]
            if _tail_v:
                _clean_cn = [(_norm_match(x[1]), str(x[1])) for x in clean]
                _prev_put_t = _last_lt
                for _at, _an in _tail_v[-2:]:
                    if dur and float(dur) > 0 and _at > float(dur) + 1.0:
                        continue
                    best_line = None
                    for _cn, _ctxt in reversed(_clean_cn):
                        if len(_cn) < 3:
                            continue
                        sm = _dlm.SequenceMatcher(None, _cn, _an).find_longest_match(0, len(_cn), 0, len(_an))
                        if _an in _cn or sm.size >= 4:
                            best_line = _ctxt
                            break
                    if best_line is not None and _at > _prev_put_t + 0.4:
                        _t_put = round(_at, 2)
                        if not dur or float(dur) <= 0 or _t_put <= float(dur):
                            lines.append([_t_put, best_line])
                            _prev_put_t = _t_put
    except Exception:
        pass

    # 计算输出对 ASR 人声段的覆盖比例，供策略判断是否后半首还有别的歌
    asr_seg = [x for x in ((asr_data or {}).get('lines') or []) if isinstance(x, (list, tuple)) and len(x) >= 2 and len(_norm_match(x[1])) >= 3]
    cov_hits = 0
    if asr_seg and lines:
        out_n = [(float(o[0]), _norm_match(o[1])) for o in lines]
        for a in asr_seg:
            at, an = float(a[0]), _norm_match(a[1])
            near = False
            for ot, on in out_n:
                if abs(ot - at) <= 4.2 and _text_match(an, on)[0] >= 0.25:
                    near = True
                    break
            if near:
                cov_hits += 1
    asr_cov = (cov_hits / float(len(asr_seg))) if asr_seg else 0.0
    dropped = max(0, len(clean) - len(lines))
    confirmed_n = sum(1 for r in out_pairs if r[3] == 'confirmed')
    interp_n = sum(1 for r in out_pairs if r[3] == 'interp')
    conf_ratio = confirmed_n / float(max(1, len(clean)))
    anchored_ok = bool(anchors >= 3 and confirmed_n >= max(3, int(round(len(clean) * 0.30))) and confirmed_n >= 3)
    studio_reused = False
    if live_mode and lines:
        orig_by_norm = {}
        for x in clean:
            try:
                orig_by_norm.setdefault(_norm_match(x[1]), []).append(float(x[0]))
            except Exception:
                continue
        diffs = []
        for t, txt in lines:
            cand_ts = orig_by_norm.get(_norm_match(txt))
            if cand_ts:
                diffs.append(min(abs(float(t) - ot) for ot in cand_ts))
        if diffs:
            same_r = sum(1 for d in diffs if d <= 0.8) / float(len(diffs))
            studio_reused = bool(same_r >= 0.70 and (not anchored_ok or conf_ratio < 0.30))
    live_reanchored = bool(live_mode and lines and anchored_ok and not studio_reused)
    note = ('拟合时间倍率 %.3f、整体偏移 %+.2fs，人声锚点 %d 个，%d/%d 句吸附到真实起音，剔除/未采用 %d 句'
            % (scale_show, shift_show, anchors, confirmed_n, len(clean), dropped))
    if live_mode:
        if live_reanchored:
            note += '；现场/改编版已按本曲真实人声逐句重锚（确认 %d/%d 句、紧邻插值 %d 句）' % (confirmed_n, len(clean), interp_n)
        elif studio_reused:
            note += '；现场/改编版未取得足够本曲人声锚点且结果与原版时间轴几乎一致，拒绝盲用原版时间轴'
        else:
            note += '；现场/改编版本曲人声锚点不足（%d 个、确认 %d/%d 句），拒绝沿用原版时间轴' % (anchors, confirmed_n, len(clean))
    return {
        'ok': bool(lines) and (not live_mode or live_reanchored),
        'lines': lines,
        'scale': s,
        'shift': b,
        'anchors': int(anchors),
        'confirmed': int(confirmed_n),
        'interp': int(interp_n),
        'total': len(clean),
        'confirmed_ratio': round(conf_ratio, 3),
        'asr_coverage': round(asr_cov, 3),
        'dropped': dropped,
        'median_residual': med_res,
        'live': bool(live_mode),
        'live_reanchored': bool(live_reanchored),
        'studio_reused': bool(studio_reused),
        'note': note,
    }


# ---------------------------------------------------------------------------
# 4. 原词 + AI 听写混合拼接（C 类核心，也可单测）
# ---------------------------------------------------------------------------
def mix_lrc_with_asr(lrc_lines, asr_lines, item=None, threshold=0.55, return_info=False):
    """以 ASR 真实唱出的每一句为主线拼接字幕。

    - ASR 句与原词句文本相似度 >= threshold：采用干净的原曲歌词文字，时间戳取该 ASR 句的真实开始时间。
    - 匹配不上或相似度低的 ASR 句（改词、念白、改编句、其它歌句）：直接保留 ASR 转写文字与原时间戳插入。
    - 保证每个有效 ASR 唱句都保留一行（无缺漏），时间严格递增。
    """
    lyrmod = _lyr()
    asr_clean = _clean_asr_lines_local(asr_lines, '')
    lrc_clean = _clean_lrc_lines(lrc_lines, item)
    if not asr_clean:
        res = ([], {'total': 0, 'orig_count': 0, 'asr_count': 0, 'threshold': threshold,
                    'match_note': '共 0 句：原词修正 0 句 + 本曲 AI 听写 0 句'})
        return res if return_info else res[0]

    # 粗估 LRC 到视频时间的整体偏移，仅用于多个候选并列时的邻近决胜
    rough_pairs = []
    lrc_norms = [_norm_match(x[1]) for x in lrc_clean]
    for a in asr_clean[:30]:
        an = _norm_match(a[1])
        if len(an) < 3:
            continue
        best_j, best_s = -1, 0.0
        for j, ln in enumerate(lrc_norms):
            sc = _text_match(an, ln)[0]
            if sc > best_s:
                best_s, best_j = sc, j
        if best_j >= 0 and best_s >= 0.72:
            rough_pairs.append((float(lrc_clean[best_j][0]), float(a[0])))
    rs, rb = fit_linear_transform(rough_pairs) if len(rough_pairs) >= 3 else (1.0, 0.0)
    if abs(rs - 1.0) < 0.08 and rough_pairs:
        rb = _median([y - x for x, y in rough_pairs])
        rs = 1.0
    lrc_est = [float(x[0]) * rs + rb for x in lrc_clean]

    bg_map = {}
    for j, ln in enumerate(lrc_norms):
        for k in range(max(0, len(ln) - 1)):
            bg = ln[k:k + 2]
            arr = bg_map.get(bg)
            if arr is None:
                bg_map[bg] = [j]
            elif len(arr) < 60:
                arr.append(j)

    out = []
    orig_n = 0
    asr_n = 0
    last_orig_j = -1
    last_used_time_for_j = {}

    for a in asr_clean:
        t_a = float(a[0])
        txt_a = str(a[1])
        an = _norm_match(txt_a)
        if len(an) < 2:
            # 极短语气词也按真实时间保留，不吞掉人声节点
            t_out = round(max(t_a, (out[-1][0] + 0.2) if out else 0.0), 2)
            out.append([t_out, txt_a])
            asr_n += 1
            continue

        cand_idx = set()
        for k in range(max(0, len(an) - 1)):
            for j in bg_map.get(an[k:k + 2], ()):
                cand_idx.add(j)
        # 邻近上次命中位置与原时间邻近位置加入候选
        if last_orig_j >= 0:
            for d in range(-4, 5):
                jj = last_orig_j + d
                if 0 <= jj < len(lrc_clean):
                    cand_idx.add(jj)
        for jj in range(min(6, len(lrc_clean))):
            cand_idx.add(jj)

        best_qual = None
        best_rank = -10.0
        for j in cand_idx:
            ln = lrc_norms[j]
            if not ln:
                continue
            sc, _m, _cov = _text_match(an, ln)
            if sc < threshold:
                continue
            dt = abs(lrc_est[j] - t_a)
            rank = sc - 0.14 * min(1.0, dt / 60.0) + (0.05 if (last_orig_j >= 0 and abs(j - last_orig_j) <= 3) else 0.0)
            if rank > best_rank:
                best_rank = rank
                best_qual = (j, sc)

        chosen_txt = txt_a
        use_orig = False
        if best_qual is not None:
            j, _sc = best_qual
            prev_t_same = last_used_time_for_j.get(j)
            # 防止 ASR 把同一长句拆成两半、两半都命中同一条完整 LRC 造成整句重复
            fragment_of_same = False
            if prev_t_same is not None and (t_a - prev_t_same) < 8.0 and out and last_orig_j == j:
                # 上一行已经展示了同一条原词全文时，当前紧邻识别段改用本段听写文字，避免重复刷整句
                fragment_of_same = True
            if not fragment_of_same:
                chosen_txt = lrc_clean[j][1]
                use_orig = True
                last_orig_j = j
                last_used_time_for_j[j] = t_a

        t_out = round(t_a, 2)
        if out and t_out <= out[-1][0]:
            t_out = round(out[-1][0] + 0.2, 2)
        out.append([t_out, chosen_txt])
        if use_orig:
            orig_n += 1
        else:
            asr_n += 1

    note = '共 %d 句：原词修正 %d 句 + 本曲 AI 听写 %d 句' % (len(out), orig_n, asr_n)
    info = {'total': len(out), 'orig_count': orig_n, 'asr_count': asr_n, 'threshold': threshold, 'match_note': note}
    return (out, info) if return_info else out


# 兼容外部以不同名称调用混合拼接算法
smart_mix_lines = mix_lrc_with_asr


# ---------------------------------------------------------------------------
# 5. 本地 ASR 缓存复用与分段识别（严格 GpuGuard 串行，不重复烧显卡）
# ---------------------------------------------------------------------------
def _asr_coverage_span(asr_data):
    lines = (asr_data or {}).get('lines') or []
    starts = []
    ends = []
    for x in lines:
        try:
            starts.append(float(x[0]))
            ends.append(float(x[2]) if len(x) >= 3 and x[2] else float(x[0]) + 2.0)
        except Exception:
            pass
    cov = float((asr_data or {}).get('covered_sec') or (asr_data or {}).get('dur') or 0)
    last_t = max(starts + ends + [cov] or [0.0])
    first_t = min(starts) if starts else 0.0
    return first_t, last_t, cov


def _cache_covers(asr_data, want_sec, full_dur=0.0):
    if not isinstance(asr_data, dict) or not asr_data.get('ok') or not asr_data.get('lines'):
        return False
    want = float(want_sec or 0)
    if full_dur and want <= 0:
        want = float(full_dur)
    if want <= 0:
        return True
    _f, last_t, cov = _asr_coverage_span(asr_data)
    eff = max(last_t, min(cov, want) if cov else 0.0)
    return eff >= want * 0.85 or (cov >= want * 0.85)


def _load_cached_asr_files(key):
    """只读已有本地 ASR 缓存文件（零 GPU）：返回 [(来源名, asr_dict, 覆盖秒数), ...]。"""
    lyrmod = _lyr()
    out = []
    # 1) 全曲 local_asr 缓存（直接读取，不因模型签名小变化强制重转）
    p1 = os.path.join(lyrmod.LYRIC_DIR, _safe_key(key) + '.local_asr.json')
    d1 = _read_json_file(p1)
    if d1 and d1.get('ok') and d1.get('lines'):
        _f, last_t, cov = _asr_coverage_span(d1)
        out.append(('local_asr', d1, max(cov, last_t)))
    # 2) 逐字打轴缓存（常已覆盖前 300 秒并带精确 chars）
    p2 = lyrmod._lw_asr_cache_path(key)
    d2 = _read_json_file(p2)
    if d2 and d2.get('ok') and d2.get('lines') and len(d2.get('chars') or []) >= 20:
        cov = float(d2.get('covered_sec') or 0)
        if cov <= 0:
            cov = max([float(x[2] if len(x) >= 3 and x[2] else x[0]) for x in d2['lines']] + [0.0])
        out.append(('linewise_asr', d2, cov))
    # 3) 智能分段续跑缓存
    p3 = os.path.join(lyrmod.LYRIC_DIR, _safe_key(key) + '.smart_asr.json')
    d3 = _read_json_file(p3)
    if d3 and isinstance(d3.get('segments'), list) and d3['segments']:
        out.append(('smart_segments', d3, float(d3.get('covered_to') or 0)))
    # 4) 旧版全曲 asr.json（只读，内容体检/缓存命中时也要能看到已有识别文本）
    p4 = os.path.join(lyrmod.LYRIC_DIR, _safe_key(key) + '.asr.json')
    d4 = _read_json_file(p4)
    if d4 and (d4.get('ok') is not False) and d4.get('lines'):
        _f4, last4, cov4 = _asr_coverage_span(d4)
        out.append(('asr', d4, max(cov4, last4)))
    return out


def read_cached_asr(item, max_sec=0):
    """零 GPU 读取最充足的已有 ASR 缓存；不启动任何识别。"""
    key = _item_key(item)
    if not key:
        return None
    want = float(max_sec or 0)
    dur = _lyr()._it_dur(item)
    target = min(dur, want) if (dur and want > 0) else (want or dur)
    files = _load_cached_asr_files(key)
    if not files:
        return None

    best_cov = None
    best_cov_score = -1.0
    seg_store = None
    for src, d, cov in files:
        if src == 'smart_segments':
            seg_store = d
            continue
        sc = min(cov, target) if target > 0 else cov
        if _cache_covers(d, want, dur):
            sc += 10000.0
        if sc > best_cov_score:
            best_cov_score = sc
            best_cov = (src, d, cov)

    segs_merged = None
    if seg_store:
        segs_merged = _merge_segments(seg_store.get('segments') or [], end_limit=(target if target > 0 else 0))

    # 若目标长度已由单份缓存覆盖，优先返回该完整缓存（截断到 max_sec 要求范围）
    for src, d, cov in files:
        if src == 'smart_segments':
            continue
        if _cache_covers(d, want, dur if want <= 0 else target):
            out = dict(d)
            lines = []
            for x in (d.get('lines') or []):
                if want > 0 and float(x[0]) >= want + 12.0:
                    continue
                lines.append(list(x))
            chs = []
            for c in (d.get('chars') or []):
                if want > 0 and float(c[1]) >= want + 12.0:
                    continue
                chs.append(list(c))
            out['lines'] = lines
            out['chars'] = chs
            out['from_cache'] = True
            out['cache_kind'] = src
            if want > 0:
                out['max_sec'] = want
            return out

    # 其次用分段缓存（覆盖更全时）
    if segs_merged and segs_merged.get('lines'):
        if want <= 0 or segs_merged.get('covered_to', 0) >= target * 0.85 or (best_cov and segs_merged['covered_to'] > best_cov[2]):
            return segs_merged

    # 最后退而求其次返回已有最充分的片段（调用方决定是否续跑）
    if best_cov:
        src, d, cov = best_cov
        out = dict(d)
        out['from_cache'] = True
        out['cache_kind'] = src
        out['partial_cache'] = True
        return out
    return segs_merged


def _merge_segments(segments, end_limit=0):
    """把不重叠的分段识别记录按 [ss, end) 半开区间合并，杜绝相邻段边界重复句。"""
    valid = []
    for sg in (segments or []):
        try:
            ss = float(sg.get('ss', 0))
            ee = float(sg.get('end') or (ss + float(sg.get('seg_sec') or 0)))
        except Exception:
            continue
        if ee <= ss:
            continue
        if end_limit and ss >= end_limit:
            continue
        if end_limit:
            ee = min(ee, end_limit)
        valid.append((ss, ee, sg))
    # 同一区间保留较新/较完整的记录；按起点排序并跳过重叠部分
    valid.sort(key=lambda x: (x[0], -x[1]))
    lines, chars = [], []
    langs = []
    covered_intervals = []
    cursor = -1.0
    last_lang = ''
    for ss, ee, sg in sorted(valid, key=lambda x: x[0]):
        lo = max(ss, cursor) if cursor > ss else ss
        # 若本段与前段完全重叠则跳过；若部分重叠只保留未覆盖部分
        if lo >= ee - 0.5 and cursor > ss:
            continue
        take_lo = max(ss, covered_until(lo, covered_intervals))
        for x in (sg.get('lines') or []):
            try:
                t = float(x[0])
            except Exception:
                continue
            if take_lo - 0.05 <= t < ee - 0.05:
                lines.append(list(x))
        for c in (sg.get('chars') or []):
            try:
                ct = float(c[1])
            except Exception:
                continue
            if take_lo - 0.05 <= ct < ee - 0.05:
                chars.append(list(c))
        covered_intervals.append((ss, ee))
        cursor = max(cursor, ee)
        lg = str(sg.get('lang') or '')
        if lg:
            last_lang = lg
            langs.append(lg)
    lines.sort(key=lambda x: float(x[0]))
    chars.sort(key=lambda x: float(x[1]))
    top_lang = max(set(langs), key=langs.count) if langs else ''
    covered_to = max([iv[1] for iv in covered_intervals] + [0.0])
    return {
        'ok': True, 'lines': lines, 'chars': chars, 'lang': top_lang, 'langs': [top_lang] if top_lang else [],
        'covered_to': round(covered_to, 2), 'dur': round(covered_to, 2), 'from_cache': True, 'cache_kind': 'smart_segments',
    }


def covered_until(t, intervals):
    """返回 t 所在已覆盖区间的右端点（若无返回 t），供合并去重叠。"""
    for a, b in sorted(intervals):
        if a - 0.05 <= t < b - 0.05:
            return b
    return t


def _ffmpeg_exe():
    try:
        return _songid()._ffmpeg_bin()
    except Exception:
        return shutil.which('ffmpeg') or 'ffmpeg'


def _segment_asr_once(item, ss, seg_sec, lang=None, ignore_bg_pregen=False):
    """对 [ss, ss+seg_sec) 切片单独调 asr_anchor full 模式（整段持有 gpu_slot，严格单个子进程）。"""
    import app as _app
    key = _item_key(item)
    ss = max(0.0, float(ss))
    seg_sec = max(20.0, float(seg_sec))
    src, is_local = _lyr()._resolve_asr_audio(item)
    if not src:
        return {'ok': False, 'error': '无法获取音频地址'}

    ff = _ffmpeg_exe()
    with tempfile.TemporaryDirectory(prefix='smart_asr_') as tmpd:
        wav_p = os.path.join(tmpd, 'seg.wav')
        hdr = []
        if not is_local:
            hdr = ['-headers', 'Referer: https://www.bilibili.com/\r\nUser-Agent: %s\r\n' % _app.UA]
        base = [ff, '-y', '-nostdin', '-v', 'error'] + hdr
        tail = ['-vn', '-ac', '1', '-ar', '16000', '-f', 'wav', wav_p]
        cmd1 = base + ['-ss', '%.2f' % ss, '-i', src, '-t', '%.2f' % seg_sec] + tail
        ok_cut = False
        try:
            pr = subprocess.run(cmd1, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=100,
                                creationflags=(0x08000000 if os.name == 'nt' else 0))
            ok_cut = (pr.returncode == 0 and os.path.isfile(wav_p) and os.path.getsize(wav_p) > 16000 * 2 * 8)
        except Exception:
            ok_cut = False
        if not ok_cut and ss > 1.0:
            # 远端流不支持快速定位时退回从头解码定位
            cmd2 = base + ['-i', src, '-ss', '%.2f' % ss, '-t', '%.2f' % seg_sec] + tail
            try:
                pr2 = subprocess.run(cmd2, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180,
                                     creationflags=(0x08000000 if os.name == 'nt' else 0))
                ok_cut = (pr2.returncode == 0 and os.path.isfile(wav_p) and os.path.getsize(wav_p) > 16000 * 2 * 8)
            except Exception:
                ok_cut = False
        if not ok_cut:
            return {'ok': False, 'error': '分段音频切片失败（起点 %.0fs）' % ss}

        out_p = os.path.join(tmpd, 'asr_out.json')
        lyrmod = _lyr()
        cmd_asr = lyrmod._asr_anchor_cmd(out_p, wav_p, int(seg_sec), True, True, str(lang or ''))
        env = lyrmod._asr_child_env()
        cwd = lyrmod._asr_child_cwd()
        has_cuda = lyrmod._has_cuda_ok()
        to = (max(110.0, min(260.0, seg_sec * 0.7 + 45.0)) if has_cuda else max(240.0, min(600.0, seg_sec * 1.8 + 90.0)))
        t_asr_seg = time.time()
        try:
            with _ml().gpu_slot('智能分段字幕 ' + _title_of(item)[:26], kind='asr', timeout=180):
                proc_s = subprocess.Popen(cmd_asr, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                          env=env, cwd=cwd, creationflags=(0x08000000 if os.name == 'nt' else 0))
                while proc_s.poll() is None:
                    if _should_abort(key, t_asr_seg, manual_task=False, ignore_bg_pregen=ignore_bg_pregen):
                        try:
                            proc_s.kill()
                            proc_s.wait(timeout=5)
                        except Exception:
                            pass
                        return {'ok': False, 'cancelled': True, 'error': '分段识别已取消（切歌/刷新）'}
                    if time.time() - t_asr_seg > to:
                        try:
                            proc_s.kill()
                            proc_s.wait(timeout=5)
                        except Exception:
                            pass
                        return {'ok': False, 'error': '分段识别超时（起点 %.0fs）' % ss}
                    time.sleep(0.2)
                out_s, _err_s = proc_s.communicate(timeout=3)
                pr = type('P', (), {'returncode': proc_s.returncode, 'stdout': out_s, 'stderr': _err_s})()
        except Exception as _e_seg:
            if _should_abort(key, t_asr_seg, ignore_bg_pregen=ignore_bg_pregen):
                return {'ok': False, 'cancelled': True, 'error': '分段识别已取消（切歌/刷新）'}
            return {'ok': False, 'error': '分段识别异常：%s' % str(_e_seg)[:80]}
        except Exception as e:
            return {'ok': False, 'error': '分段识别异常：%s' % str(e)[:100]}
        d = _read_json_file(out_p)
        if not d or not d.get('ok'):
            return {'ok': False, 'error': str((d or {}).get('error') or '分段识别未产出结果')[:120]}

        # 平移到全局视频时间轴，并严格裁剪在 [ss, ss+seg_sec) 内
        lines, chars = [], []
        for x in (d.get('lines') or []):
            try:
                t = ss + float(x[0])
                te = ss + float(x[2]) if len(x) >= 3 and x[2] else t + 2.0
            except Exception:
                continue
            if ss - 0.05 <= t < ss + seg_sec - 0.05:
                lines.append([round(t, 2), str(x[1]), round(te, 2)])
        for c in (d.get('chars') or []):
            try:
                ct = ss + float(c[1])
                ce = ss + float(c[2]) if len(c) >= 3 else ct + 0.1
            except Exception:
                continue
            if ss - 0.05 <= ct < ss + seg_sec - 0.05:
                chars.append([c[0], round(ct, 2), round(ce, 2)])
        return {
            'ok': True, 'ss': round(ss, 2), 'end': round(ss + seg_sec, 2), 'seg_sec': round(seg_sec, 2),
            'lines': lines, 'chars': chars, 'lang': d.get('lang') or str(lang or ''),
            'langs': d.get('langs') or [], 'device': d.get('device') or '', 'ts': time.time(),
        }


def _save_smart_segments(key, seg_map):
    lyrmod = _lyr()
    segs = sorted(seg_map.values(), key=lambda s: float(s.get('ss') or 0))
    covered_to = max([float(s.get('end') or 0) for s in segs] + [0.0])
    payload = {'ok': True, 'segments': segs[-120:], 'covered_to': round(covered_to, 2), 'updated': time.time()}
    try:
        _write_json_atomic(os.path.join(lyrmod.LYRIC_DIR, _safe_key(key) + '.smart_asr.json'), payload)
    except Exception:
        pass


def _window_from_cached_file(d, ss, ee):
    lines = []
    for x in (d.get('lines') or []):
        if isinstance(x, (list, tuple)) and len(x) >= 2 and ss - 0.05 <= float(x[0]) < ee - 0.05:
            lines.append(list(x))
    chars = []
    for c in (d.get('chars') or []):
        if isinstance(c, (list, tuple)) and len(c) >= 2 and ss - 0.05 <= float(c[1]) < ee - 0.05:
            chars.append(list(c))
    return lines, chars


def run_asr_full(item, lang=None, max_sec=0, budget='balanced', manual_fast=False, force=False, should_abort=None,
                 ignore_bg_pregen=False):
    """获取本曲本地 ASR（优先复用缓存，不够时才识别；超长合集分段串行识别并支持续跑）。

    force 仅表示调用方希望刷新歌词，默认不重转音频转写缓存；音频转写只在没有足够缓存时运行。
    """
    key = _item_key(item)
    if not item or not key:
        return {'ok': False, 'error': '曲目不存在'}
    lyrmod = _lyr()
    dur = float(lyrmod._it_dur(item) or item.get('duration') or 0)
    max_sec_f = float(max_sec or 0)
    b = budget if budget in BUDGETS else get_cfg()['budget']

    # 1) 常规单曲或明确限定短片窗口：先看已有缓存能否完整覆盖
    target_want = (min(dur, max_sec_f) if (dur and max_sec_f > 0) else (max_sec_f or dur))
    cached_direct = read_cached_asr(item, max_sec=max_sec_f)
    if cached_direct and cached_direct.get('ok') and cached_direct.get('lines'):
        # 若目标是全曲且时长超过 600 秒，分段缓存可能只覆盖了一部分，进入下方分段续跑逻辑
        covered_enough = _cache_covers(cached_direct, max_sec_f, dur if max_sec_f <= 0 else target_want)
        if max_sec_f > 0 and covered_enough:
            _try_sync_chars(key, cached_direct)
            return cached_direct
        if max_sec_f <= 0 and dur <= 600 and covered_enough:
            _try_sync_chars(key, cached_direct)
            return cached_direct
        if max_sec_f <= 0 and dur > 600 and covered_enough and dur - float(cached_direct.get('covered_to') or _asr_coverage_span(cached_direct)[1]) < 25:
            _try_sync_chars(key, cached_direct)
            return cached_direct

    # 2) 常规长度（<=600 秒）直接复用 lyrics._fast_local_asr 标准缓存与同步逻辑（一次识别整首最省模型加载）
    if dur <= 600 and (max_sec_f <= 0 or max_sec_f <= 600):
        ms_arg = int(max_sec_f) if (max_sec_f > 0 and (not dur or max_sec_f < dur - 2)) else 0
        block = lyrmod._local_asr_block_reason()
        if block:
            if cached_direct and cached_direct.get('lines'):
                return cached_direct
            return {'ok': False, 'error': block}
        try:
            # 外层 gpu_slot 与内部 _gpu_heavy_slot 同线程可重入，保证冷却与唯一槽位贯穿整个子进程生命周期
            with _ml().gpu_slot('智能全曲字幕识别 ' + _title_of(item)[:26], kind='asr', timeout=180):
                ar = lyrmod._fast_local_asr(item, lang=lang, rebuild=False, max_sec=ms_arg, manual=True)
        except Exception as e:
            ar = {'ok': False, 'error': '本地识别异常：%s' % str(e)[:100]}
        if isinstance(ar, dict) and ar.get('ok') and ar.get('lines'):
            _try_sync_chars(key, ar)
            ar['cache_kind'] = 'fast_local_asr'
            return ar
        if cached_direct and cached_direct.get('lines'):
            cached_direct['partial_cache'] = True
            return cached_direct
        return ar if isinstance(ar, dict) else {'ok': False, 'error': '本地识别无返回'}

    # 3) 超长可视化/合集：按 240 秒段网格补齐缺口，逐段保存，切歌/手动优先时在段间立即让位
    seg_len = 240
    if max_sec_f > 0:
        limit_end = min(dur or max_sec_f, max_sec_f)
    elif manual_fast:
        limit_end = min(dur or 3600.0, 7200.0)
    elif b == 'eco':
        limit_end = min(dur or 480.0, 480.0)
    elif b == 'fast':
        limit_end = min(dur or 1800.0, 1800.0)
    else:
        limit_end = min(dur or 1200.0, 1200.0)
    limit_end = max(seg_len, limit_end)

    seg_file = os.path.join(lyrmod.LYRIC_DIR, _safe_key(key) + '.smart_asr.json')
    seg_store = _read_json_file(seg_file) or {}
    seg_map = {}
    for sg in (seg_store.get('segments') or []):
        try:
            seg_map[int(round(float(sg.get('ss') or 0)))] = sg
        except Exception:
            pass

    # 可复用的已有大段缓存区间（如 linewise 前 300 秒）
    reusable = []
    for src, d, cov in _load_cached_asr_files(key):
        if src in ('local_asr', 'linewise_asr') and cov > 20:
            reusable.append((0.0, min(float(limit_end), cov), d))

    block = lyrmod._local_asr_block_reason()
    new_done = 0
    cancelled_flag = False
    ss = 0.0
    while ss < limit_end - 1.0:
        ee = min(limit_end, ss + seg_len)
        k_ss = int(round(ss))
        if k_ss in seg_map and float(seg_map[k_ss].get('end') or 0) >= ee - 1.0:
            ss = ee
            continue
        # 若已有缓存完整覆盖该网格段则直接切片复用，不跑 Whisper
        reused_seg = None
        for ra, rb, rd in reusable:
            if ra <= ss + 0.5 and rb >= ee - 1.0:
                ln, ch = _window_from_cached_file(rd, ss, ee)
                reused_seg = {
                    'ok': True, 'ss': ss, 'end': ee, 'seg_sec': ee - ss,
                    'lines': ln, 'chars': ch, 'lang': rd.get('lang') or rd.get('asr_lang') or '',
                    'from_reuse': True, 'ts': time.time(),
                }
                break
        if reused_seg is not None:
            seg_map[k_ss] = reused_seg
            ss = ee
            continue

        if block:
            break
        if callable(should_abort) and should_abort():
            raise _Preempted('长视频分段识别在段间让位给当前优先任务')
        _set_stage(key, '长视频分段识别中（第 %d~%d 秒）' % (int(ss), int(ee)), min(45.0, 10.0 + ss / max(1.0, limit_end) * 35.0))
        sg = _segment_asr_once(item, ss, ee - ss, lang=lang, ignore_bg_pregen=ignore_bg_pregen)
        if sg.get('ok'):
            seg_map[k_ss] = sg
            new_done += 1
            _save_smart_segments(key, seg_map)
        else:
            sg_fail_note = str(sg.get('error') or '')[:100]
            _ml_log_safe('分段识别未完成（%.0fs）：%s' % (ss, sg_fail_note), key)
            if sg.get('cancelled'):
                # W111-V6：子段被取消（切歌/让位）时立即停止网格循环，不再空扫剩余网格并透传 cancelled
                cancelled_flag = True
                break
        ss = ee

    _save_smart_segments(key, seg_map)
    # 用统一时间线拼装所有已缓存网格段与可复用片段：网格段优先，非网格片段跳过已覆盖区间，杜绝边界重复
    pieces = []
    for sg in seg_map.values():
        pieces.append((float(sg.get('ss') or 0), float(sg.get('end') or 0), True, sg))
    for ra, rb, rd in reusable:
        pieces.append((ra, rb, False, {'lines': rd.get('lines') or [], 'chars': rd.get('chars') or []}))
    # 网格段在前处理以先占位时间线
    pieces.sort(key=lambda p: (0 if p[2] else 1, p[0], p[1]))
    grid_iv = [(float(sg.get('ss') or 0), float(sg.get('end') or 0)) for sg in seg_map.values()]
    m_lines, m_chars = [], []
    for ss0, ee0, is_grid, obj in pieces:
        for x in (obj.get('lines') or []):
            t = float(x[0])
            if t < 0 or t >= limit_end - 0.05:
                continue
            if (not is_grid) and any(a - 0.2 <= t < b - 0.2 for a, b in grid_iv):
                continue
            m_lines.append(list(x))
        for c in (obj.get('chars') or []):
            ct = float(c[1])
            if ct < 0 or ct >= limit_end - 0.05:
                continue
            if (not is_grid) and any(a - 0.2 <= ct < b - 0.2 for a, b in grid_iv):
                continue
            m_chars.append(list(c))
    m_lines.sort(key=lambda x: float(x[0]))
    m_chars.sort(key=lambda x: float(x[1]))
    # 去除跨来源残余的极近重复行
    ded_l = []
    for x in m_lines:
        if ded_l and abs(float(x[0]) - float(ded_l[-1][0])) < 1.2 and _norm_match(x[1]) == _norm_match(ded_l[-1][1]):
            continue
        ded_l.append(x)
    langs = []
    for s in seg_map.values():
        if s.get('lang'):
            langs.append(s.get('lang'))
    top_lang = max(set(langs), key=langs.count) if langs else (lang or '')

    full_target = min(dur, max_sec_f) if (dur and max_sec_f > 0) else (dur or limit_end)
    partial = bool(covered_max_end(seg_map, limit_end) < full_target - 15.0)
    out = {
        'ok': bool(ded_l), 'lines': ded_l, 'chars': m_chars,
        'lang': top_lang, 'langs': [top_lang] if top_lang else [],
        'dur': round(covered_max_end(seg_map, limit_end), 2),
        'covered_to': round(covered_max_end(seg_map, limit_end), 2),
        'max_sec': max_sec_f, 'partial': partial, 'from_cache': (new_done == 0),
        'cache_kind': 'smart_segments', 'cancelled': cancelled_flag,
    }
    if not out['ok']:
        if cached_direct and cached_direct.get('lines'):
            return cached_direct
        return {'ok': False, 'cancelled': cancelled_flag,
                'error': ('分段识别已取消' if cancelled_flag else (block or '长视频分段识别未得到有效唱词'))}
    _try_sync_chars(key, out)
    return out


def covered_max_end(seg_map, cap):
    """从 0 秒起连续被分段覆盖到的最远秒数（中间断档时不虚报后续覆盖）。"""
    ivs = sorted((float(sg.get('ss') or 0), min(cap, float(sg.get('end') or 0))) for sg in (seg_map or {}).values())
    cur = 0.0
    for a, b in ivs:
        if b <= cur + 0.5:
            continue
        if a <= cur + 1.5:
            cur = max(cur, b)
        else:
            break
    return cur


def _try_sync_chars(key, asr_data):
    try:
        chs = asr_data.get('chars') or []
        if len(chs) >= 30:
            _lyr()._sync_linewise_chars_from_asr(key, asr_data)
    except Exception:
        pass


def _ml_log_safe(msg, key=''):
    try:
        _ml().log_event('lyric', '智能字幕引擎', detail=msg, status='info')
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 6. 曲库 LRC 获取（正文反查 / 标题搜索 / 听歌识曲）
# ---------------------------------------------------------------------------
def _artists_str(song):
    arr = song.get('artists') or song.get('ar') or []
    return ' / '.join(str(a.get('name')) for a in arr if isinstance(a, dict) and a.get('name'))


def _candidate_from_song(song, lrc_text, score=0.0, extra=None):
    lyrmod = _lyr()
    raw = lyrmod.parse_lrc(lrc_text or '')
    clean = _clean_lrc_lines(raw, None)
    if len(clean) < 4:
        return None
    name = str(song.get('name') or '').strip()
    ar = _artists_str(song)
    d = {
        'ok': True, 'source': 'netease', 'source_name': '网易云音乐',
        'match': name + ((' - ' + ar) if ar else ''),
        'song_name': name, 'artist': ar, 'song_id': song.get('id'),
        'aliases': list(song.get('alias') or song.get('alia') or []) + list(song.get('tns') or []),
        'duration': (float(song.get('duration') or 0) / 1000.0) if song.get('duration') else None,
        'lines': clean, 'has_time': True, 'time_ok': True, 'score': score,
    }
    if extra:
        d.update(extra)
    return d


def _pool_map(fn, items, max_workers=4, timeout_budget=10.0):
    """有总时限的并发执行器；超时后立即返回已完成结果，不拖住前台/后台策略。"""
    items = list(items or [])
    if not items:
        return []
    results = []
    ex = ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(items))), thread_name_prefix='smart-lrc')
    deadline = time.time() + max(0.5, float(timeout_budget))
    try:
        futs = [ex.submit(fn, it) for it in items]
        pending = list(futs)
        for fut in futs:
            rem = deadline - time.time()
            if rem <= 0:
                break
            try:
                r = fut.result(timeout=rem)
                results.append(r)
            except Exception:
                continue
    finally:
        ex.shutdown(wait=False)
    return results


def _title_queries(item, q=''):
    # 统一走 lyrics._queries_for 单一查询源（完整视频标题主搜索 + 安全分P明确曲名补充 + 泛词过滤）
    lyrmod = _lyr()
    try:
        return list(lyrmod._queries_for(item, q))[:8]
    except Exception:
        t = item.get('search_title') or item.get('title') or ''
        return [t] if t else []


def _search_lrc_by_title(item, q='', max_queries=3, max_songs=5, timeout_budget=10.0):
    lyrmod = _lyr()
    qs = _title_queries(item, q)[:max_queries]
    if not qs:
        return []
    t0 = time.time()

    def do_search(query):
        songs = lyrmod.ne_search(query, limit=10, stype=1) or []
        scored = []
        for rk, s in enumerate(songs):
            if not isinstance(s, dict) or not s.get('id'):
                continue
            sc_obj = dict(s)
            if not sc_obj.get('artists') and sc_obj.get('ar'):
                sc_obj['artists'] = sc_obj['ar']
            if not sc_obj.get('duration') and sc_obj.get('dt'):
                sc_obj['duration'] = sc_obj['dt']
            sc_obj['_rk'] = rk
            try:
                sc = lyrmod._score(sc_obj, item, query, qs[:5])
            except Exception:
                sc = 20.0 - rk
            scored.append((sc, rk, query, sc_obj))
        return scored

    per_q = _pool_map(do_search, qs, max_workers=min(3, len(qs)), timeout_budget=max(2.0, timeout_budget * 0.55))
    pool = {}
    for scored in per_q:
        if not isinstance(scored, list):
            continue
        for sc, rk, query, s in scored:
            sid = s['id']
            if sid not in pool or sc > pool[sid][0]:
                pool[sid] = (sc, rk, query, s)
    ranked = sorted(pool.values(), key=lambda x: -x[0])[:max_songs * 2]
    if not ranked:
        return []

    def fetch_lrc(entry):
        sc, rk, query, s = entry
        rem = max(2.0, timeout_budget - (time.time() - t0) - 0.5)
        # ne_lyric 内部超时 12s；在独立小线程池中由外层剩余预算截断返回
        txt = lyrmod.ne_lyric(s.get('id'))
        return _candidate_from_song(s, txt, score=sc, extra={'query': query, 'name_ns': s.get('name_ns')})

    remain = max(1.0, timeout_budget - (time.time() - t0))
    cands = _pool_map(fetch_lrc, ranked, max_workers=min(5, len(ranked)), timeout_budget=remain)
    out = []
    seen_txt = set()
    for c in cands:
        if not c or not c.get('ok'):
            continue
        sig = tuple(x[1] for x in c['lines'][:12])
        if sig in seen_txt:
            continue
        seen_txt.add(sig)
        out.append(c)
    out.sort(key=lambda c: -float(c.get('score') or 0))
    return out[:max_songs]


def _pick_asr_snippets(asr_lines, count=3, window_sec=None, start_after=None):
    """挑选具有辨识度且时间分散的识别句做歌词正文反查。"""
    pool = []
    for x in (asr_lines or []):
        t = float(x[0])
        if start_after is not None and t < start_after:
            continue
        if window_sec is not None and start_after is None and t > window_sec:
            continue
        txt = str(x[1] or '').strip()
        nn = _norm_match(txt)
        if len(nn) < 6 or (not _KANA_RE.search(txt) and not re.search(r'[\u4e00-\u9fff]', txt) and len(nn) < 13):
            continue
        pool.append((t, txt, nn))
    if not pool:
        for x in (asr_lines or []):
            txt = str(x[1] or '').strip()
            nn = _norm_match(txt)
            if len(nn) >= 4:
                pool.append((float(x[0]), txt, nn))
    if not pool:
        return []
    chosen = []
    # 依次取首句、1/3 处、2/3 处较长的句子，避免三句全挤在同一乐句
    target_fracs = [0.0, 0.35, 0.68, 0.85]
    for frac in target_fracs:
        idx = min(len(pool) - 1, int(round(frac * (len(pool) - 1))))
        cand_order = sorted(range(max(0, idx - 2), min(len(pool), idx + 3)),
                            key=lambda i: -len(pool[i][2]))
        for i in cand_order:
            p = pool[i]
            if all(abs(p[0] - c[0]) >= 6.0 and p[1] != c[1] for c in chosen):
                chosen.append(p)
                break
        if len(chosen) >= count:
            break
    return [(round(p[0], 2), p[1][:28]) for p in chosen[:count]]


def _search_lrc_by_snippets(asr_lines, max_snippets=3, per_snip=5, timeout_budget=10.0, window_sec=None):
    """用 ASR 听写出的歌词句去网易云 stype=1006 歌词正文反查原曲 LRC。"""
    lyrmod = _lyr()
    snips = _pick_asr_snippets(asr_lines, count=max_snippets, window_sec=window_sec)
    if not snips:
        return []
    t0 = time.time()

    def search_one(entry):
        idx, (at, txt) = entry
        songs = lyrmod.ne_search(txt, limit=per_snip, stype=1006) or []
        out = []
        for rk, s in enumerate(songs):
            if isinstance(s, dict) and s.get('id'):
                out.append((s['id'], idx, rk, s, txt))
        return out

    res_lists = _pool_map(search_one, list(enumerate(snips)), max_workers=min(3, len(snips)),
                          timeout_budget=max(2.0, timeout_budget * 0.5))
    song_hits = {}
    for lst in res_lists:
        if not isinstance(lst, list):
            continue
        for sid, sidx, rk, s, qtxt in lst:
            ent = song_hits.setdefault(sid, {'song': s, 'snip_idx': set(), 'best_rank': 99, 'first_sidx': sidx, 'q': qtxt})
            ent['snip_idx'].add(sidx)
            ent['best_rank'] = min(ent['best_rank'], rk)
            if rk < ent.get('best_rk_all', 99):
                ent['best_rk_all'] = rk
    if not song_hits:
        return []
    ranked = sorted(song_hits.values(), key=lambda e: (-len(e['snip_idx']), e['best_rank'], e['first_sidx']))
    ranked = ranked[:max(6, max_snippets * 2)]

    def fetch(ent):
        txt = lyrmod.ne_lyric(ent['song'].get('id'))
        return _candidate_from_song(ent['song'], txt, score=40.0, extra={
            'snippet_query': ent['q'], 'snippet_hits': len(ent['snip_idx']), 'from_snippet': True,
        })

    rem = max(1.5, timeout_budget - (time.time() - t0))
    cands = _pool_map(fetch, ranked, max_workers=min(5, len(ranked)), timeout_budget=rem)
    out = []
    seen = set()
    for c in cands:
        if not c or not c.get('ok'):
            continue
        sig = tuple(x[1] for x in c['lines'][:10])
        if sig in seen:
            continue
        seen.add(sig)
        out.append(c)
    out.sort(key=lambda c: (-int(c.get('snippet_hits') or 1), str(c.get('song_id'))))
    return out


def _songid_candidates(item, budget='balanced', manual_fast=False, timeout_s=40.0):
    """调用 song_id 现成的单曲执行入口（auto_lyric=False 绝不改写正式歌词缓存），并读取缓存识曲结果。"""
    key = _item_key(item)
    sid_mod = _songid()
    rec = None
    try:
        rec = sid_mod.read_result(key)
    except Exception:
        rec = None
    fresh_cache = bool(rec and rec.get('matched') and time.time() - float(rec.get('ts') or 0) < 14 * 86400)
    failed_recent = bool(rec and not rec.get('matched') and time.time() - float(rec.get('ts') or 0) < 1800)
    # W15-A：纯音乐/鬼畜视频不使用识曲原词候选；档案已有识曲结果时自动路径不再重复识曲（人工强制除外）
    try:
        _lyr_sid = _lyr()
        _meme_sid = bool((_lyr_sid.detect_meme_video(item) or {}).get('is_meme'))
        _conf_sid = bool(_lyr_sid._songid_conflict_info(item, {'song_id_applied': True}))
        if _lyr_sid._is_instrumental_like(item) or _meme_sid or _conf_sid:
            return rec, []
    except Exception:
        pass
    if not manual_fast:
        try:
            import lyric_archive as _arc_sid3
            if _arc_sid3.should_skip_auto(key, _arc_sid3.OP_SONGID, item):
                if not rec:
                    _ent_s = _arc_sid3.get_entry(key, _arc_sid3.OP_SONGID)
                    _rs = (_ent_s or {}).get('result') or {}
                    if _rs.get('matched'):
                        rec = {'matched': True, 'title': _rs.get('title') or '', 'artist': _rs.get('artist') or '',
                               'origin_text': _rs.get('origin_text') or '', 'source': 'archive',
                               'ts': (_ent_s or {}).get('ts') or 0}
                return rec, []
        except Exception:
            pass

    if not fresh_cache and not failed_recent and (budget != 'eco' or manual_fast):
        try:
            if sid_mod.core_ready():
                box = {'done': False}

                def _run():
                    try:
                        # _run_one 内部走 GpuGuard('songid') 与自身锁；auto_lyric=False 只保存识曲指纹结果
                        sid_mod._run_one({
                            'key': key, 'item': item, 'force': False, 'auto_lyric': False,
                            'priority': 0, 'origin': 'smart_lyric',
                        })
                    finally:
                        box['done'] = True

                th = threading.Thread(target=_run, daemon=True, name='smart-songid-' + key[:10])
                th.start()
                th.join(timeout=max(8.0, float(timeout_s)))
                rec = sid_mod.read_result(key) or rec
        except Exception as e:
            _ml_log_safe('听歌识曲调用跳过：%s' % str(e)[:90], key)

    cands = []
    if rec and rec.get('matched'):
        title_s = str(rec.get('title') or '').strip()
        artist_s = str(rec.get('artist') or '').strip()
        # 1) song_id 之前已匹配好的候选 LRC 文件（若有，仍需过我们的 ASR 核验）
        try:
            lj = _read_json_file(sid_mod.lyric_result_path(key)) or {}
            lc = lj.get('lyric')
            if isinstance(lc, dict) and len(lc.get('lines') or []) >= 4:
                cands.append(dict(lc, from_songid=True, songid_title=title_s, songid_artist=artist_s))
        except Exception:
            pass
        # 2) 直接使用识曲返回的网易云 ne_id 拉原词
        lyrmod = _lyr()
        ne_id = rec.get('ne_id')
        if ne_id:
            c = _candidate_from_song(
                {'id': ne_id, 'name': rec.get('ne_title') or title_s, 'artists': [{'name': artist_s}]},
                lyrmod.ne_lyric(ne_id), score=70.0,
                extra={'from_songid': True, 'songid_title': title_s, 'songid_artist': artist_s})
            if c:
                cands.append(c)
        # 3) 歌名 + 歌手补搜版本（不同原词版本）
        queries = []
        if title_s:
            queries.append(('%s %s' % (title_s, artist_s)).strip())
            queries.append(title_s)
        kw = rec.get('keywords') or []
        if kw and len(queries) < 3:
            queries.append(str(kw[0]))
        if queries:
            extra_c = _search_lrc_by_title(
                {'title': queries[0], 'duration': 0, 'key': key}, q=queries[0],
                max_queries=1, max_songs=3, timeout_budget=min(9.0, max(4.0, timeout_s * 0.25)))
            for c in extra_c:
                c.update({'from_songid': True, 'songid_title': title_s, 'songid_artist': artist_s})
                cands.append(c)
        for c in cands:
            c['songid_title'] = c.get('songid_title') or title_s
            c['songid_artist'] = c.get('songid_artist') or artist_s
            if title_s and title_s not in str(c.get('match') or ''):
                c['match'] = ('%s - %s' % (title_s, artist_s)).strip(' -') + ('（原词版本：%s）' % c.get('match') if c.get('match') else '')
    return rec, cands


def _get_title_lrc_candidate(item, q='', budget='balanced', manual_fast=False, force=False, allow_slow=False):
    """标题可信时取候选 LRC：优先用现成缓存候选做核验；无缓存时走 get_lyrics；极速预算限时快搜。"""
    key = _item_key(item)
    lyrmod = _lyr()
    cur = lyrmod._read_cache(key)
    cands = []
    if cur and isinstance(cur, dict) and cur.get('lines') and cur.get('source') in lyrmod._LRC_SRC_SET:
        cands.append(dict(cur))
    want_fast = manual_fast or budget == 'fast'
    if want_fast:
        extra = _search_lrc_by_title(item, q=q, max_queries=2, max_songs=4, timeout_budget=8.0)
    elif not cands:
        # 无缓存候选：按 A1 约定走 lyrics.get_lyrics(src='auto') 多源匹配，再补少量网易云备选版本
        try:
            r = lyrmod.get_lyrics(item, src='auto', q=(q or None), force=bool(force))
            if isinstance(r, dict) and r.get('lines'):
                cands.insert(0, r)
        except Exception:
            pass
        extra = _search_lrc_by_title(item, q=q, max_queries=2, max_songs=3, timeout_budget=8.0) if budget != 'eco' else []
    else:
        # 已有缓存候选时直接交给音频核验，同时附少量同歌不同版本备选，避免多源重复等待与后台重复 ASR
        extra = [] if budget == 'eco' else _search_lrc_by_title(
            item, q=q, max_queries=2, max_songs=3, timeout_budget=8.0)
    for c in extra:
        if not c or not c.get('lines'):
            continue
        if not any(str(x.get('song_id')) == str(c.get('song_id')) and c.get('song_id') for x in cands):
            cands.append(c)
    return cands


# ---------------------------------------------------------------------------
# 7. 簇补齐与多首歌拼接辅助
# ---------------------------------------------------------------------------
def _merge_strict_sorted(lines, dur=0.0):
    arr = []
    for x in (lines or []):
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            try:
                t = float(x[0])
            except Exception:
                continue
            txt = str(x[1] or '').strip()
            if txt and len(_norm_match(txt)) >= 1:
                arr.append((t, txt))
    arr.sort(key=lambda x: x[0])
    out = []
    prev_t = -10.0
    for t, txt in arr:
        if dur and dur > 0 and t > dur + 2.0:
            continue
        t = round(max(0.0, t), 2)
        if out and t <= out[-1][0]:
            t = round(out[-1][0] + 0.2, 2)
        if out and _norm_match(out[-1][1]) == _norm_match(txt) and (t - prev_t) < 1.2:
            continue
        out.append([t, txt])
        prev_t = t
    return out


def _find_uncovered_asr_clusters(asr_clean, base_lines):
    """找出主 LRC 覆盖不到的连续 ASR 人声簇（典型：串烧后面的歌、加长片头片尾唱段/漏句）。

    区间覆盖启发式：每条候选歌词句按其起点与到下一句的间隔估算覆盖时长（2.6~7s），
    只有 ASR 句落在候选句覆盖区间之外才算未覆盖，避免候选句数少导致的漏句被漏检，
    同时不会把紧邻候选句但 ASR 识别错字的正词误判为缺失。
    """
    if not asr_clean:
        return []
    bts = sorted(float(x[0]) for x in (base_lines or []) if x and len(x) >= 2)
    cov_flags = []
    for a in asr_clean:
        try:
            ta = float(a[0])
        except Exception:
            cov_flags.append(False)
            continue
        if not bts:
            cov_flags.append(False)
            continue
        covered = False
        i = bisect.bisect_right(bts, ta + 1.5) - 1
        for j in (i, i + 1):
            if 0 <= j < len(bts):
                b = bts[j]
                gap = (bts[j + 1] - b) if j + 1 < len(bts) else 3.0
                dur_est = min(7.0, max(2.6, gap * 0.62)) if gap > 0 else 3.0
                if b - 1.5 <= ta <= b + dur_est:
                    covered = True
                    break
        cov_flags.append(covered)

    clusters = []
    cur = []
    for a, cov in zip(asr_clean, cov_flags):
        if cov:
            if cur:
                clusters.append(cur)
                cur = []
            continue
        if cur and float(a[0]) - float(cur[-1][0]) > 16.0:
            clusters.append(cur)
            cur = []
        cur.append(a)
    if cur:
        clusters.append(cur)

    out = []
    for cl in clusters:
        chars_sum = sum(len(_norm_match(x[1])) for x in cl)
        span = float(cl[-1][2] if len(cl[-1]) >= 3 else cl[-1][0] + 3) - float(cl[0][0])
        if (len(cl) >= 2 and chars_sum >= 10) or (len(cl) == 1 and chars_sum >= 9 and span >= 2.0):
            out.append(cl)
    return out


def _fill_uncovered_clusters(item, base_lines, asr_clean, asr_data, budget='balanced', manual_fast=False, max_searches=3,
                             base_match=''):
    """用「片段原词反查 + 本地 ASR 补齐」填平主 LRC 未覆盖的人声区段，保证整段字幕不断档。

    W17-L：反查补入的候选必须与本曲（或已命中主曲目 base_match）同歌且脚本语种一致；
    反查不到同歌时只保留本曲 ASR 听写，绝不把另一首（如英文歌）的曲库原词拼进后半段。
    """
    clusters = _find_uncovered_asr_clusters(asr_clean, base_lines)
    if not clusters:
        return base_lines, {'clusters': 0, 'lrc_added': 0, 'asr_added': 0, 'extra_matches': []}
    allow_search = budget != 'eco' or manual_fast
    searches_left = max(0, int(max_searches))
    lrc_added = 0
    asr_added = 0
    extra_matches = []

    # 按时间顺序分配每个簇的半开时间窗口 [w_lo, w_hi)，与主 LRC 互不重叠
    base_sorted = sorted(base_lines, key=lambda x: float(x[0]))
    windows = []
    prev_hi = 0.0
    for cl in clusters:
        c_first = float(cl[0][0])
        c_last_end = max(float(x[2]) if len(x) >= 3 and x[2] else float(x[0]) + 2.5 for x in cl)
        prev_base_t = max([float(x[0]) for x in base_sorted if float(x[0]) < c_first - 0.5] + [-1.0])
        _next_base_list = [float(x[0]) for x in base_sorted if float(x[0]) > c_last_end - 0.5]
        next_base_t = min(_next_base_list) if _next_base_list else -1.0
        w_lo = max(prev_hi, (prev_base_t + c_first) / 2.0) if prev_base_t >= 0 else max(prev_hi, c_first - 4.0)
        w_hi = ((c_last_end + next_base_t) / 2.0) if next_base_t > 0 else c_last_end + 10.0
        if w_hi <= w_lo + 0.6:
            continue
        windows.append((w_lo, w_hi, cl))
        prev_hi = w_hi

    def in_any_win(t):
        return any(wl <= t < wh for wl, wh, _ in windows)

    kept_base = [list(x)[:2] for x in base_sorted if not in_any_win(float(x[0]))]
    _base_ts = [float(x[0]) for x in base_sorted if isinstance(x, (list, tuple)) and x]
    base_min_t = min(_base_ts) if _base_ts else -1.0
    base_max_t = max(_base_ts) if _base_ts else -1.0
    block_lines = []
    for w_lo, w_hi, cl in windows:
        sub_lines = []
        if allow_search and searches_left > 0:
            searches_left -= 1
            # 从簇内挑代表句反查原曲
            rep = sorted(cl, key=lambda x: -len(_norm_match(x[1])))[:3]
            rep.sort(key=lambda x: float(x[0]))
            cand_lrcs = _search_lrc_by_snippets(rep, max_snippets=1, per_snip=4, timeout_budget=7.0)
            local_probe = {
                'ok': True, 'lang': asr_data.get('lang') or '', 'lines': cl,
                'chars': [c for c in (asr_data.get('chars') or []) if w_lo - 2.0 <= float(c[1]) < w_hi + 5.0],
            }
            for cand in cand_lrcs[:2]:
                try:
                    _cnm = str(cand.get('match') or cand.get('song_name') or cand.get('name') or '').strip()
                    _extra_nm = [base_match] if base_match else None
                    _nm_ok, _nm_ns = _lyr().song_name_relevant(_cnm, item, extra_names=_extra_nm, min_ns=24.0)
                    if not _nm_ok:
                        continue
                    if base_lines:
                        _b_pairs = [[0.0, str(x[1])] for x in base_lines if isinstance(x, (list, tuple)) and len(x) >= 2]
                        _scf, _scw = _lyr().asr_script_conflict(cand.get('lines') or [], _b_pairs, str((asr_data or {}).get('lang') or ''), item=item)
                        if _scf:
                            continue
                except Exception:
                    pass
                ver = verify_candidate_with_audio(item, cand['lines'], local_probe)
                if not ver.get('ok'):
                    continue
                al = align_lrc_to_audio(cand['lines'], local_probe, item, None,
                                        drop_unmatched=True, global_reorder=False, keep_interpolated=False)
                in_win = [x for x in (al.get('lines') or []) if w_lo <= float(x[0]) < w_hi]
                if len(in_win) >= 2:
                    sub_lines = in_win
                    mname = str(cand.get('match') or '').strip()
                    if mname and mname not in extra_matches:
                        extra_matches.append(mname)
                    break
        if sub_lines:
            block_lines.extend(sub_lines)
            lrc_added += len(sub_lines)
        else:
            # W17-L：未找到同歌原词时，只有「主歌词时间跨度之外」（片头/片尾额外唱段/另一段新歌）或
            # 「主歌词相邻两句之间存在大空档（整段缺失，>=18s）」的区段才用本曲 ASR 兜底补入；
            # 主歌词密集覆盖区内的未覆盖 ASR 多是人声识别错字/时间抖动，不把听写错词混进干净原词（防后半段乱拼）。
            _cl_t0 = float(cl[0][0])
            _cl_end = max(float(x[2]) if len(x) >= 3 and x[2] else float(x[0]) + 2.0 for x in cl)
            _prev_b = max([t for t in _base_ts if t <= _cl_t0 + 0.5] + [-1.0])
            _nex_c = [t for t in _base_ts if t >= _cl_end - 0.5]
            _next_b = min(_nex_c) if _nex_c else -1.0
            _outside = (base_min_t < 0) or (w_hi <= base_min_t + 3.0) or (w_lo >= base_max_t - 3.0)
            _big_gap = (_prev_b >= 0 and _next_b >= 0 and (_next_b - _prev_b) >= 18.0)
            if _outside or _big_gap:
                asr_in = [[round(float(x[0]), 2), str(x[1])] for x in cl if w_lo <= float(x[0]) < w_hi]
                block_lines.extend(asr_in)
                asr_added += len(asr_in)

    merged = _merge_strict_sorted(kept_base + block_lines, dur=_lyr()._it_dur(item))
    return merged, {'clusters': len(windows), 'lrc_added': lrc_added, 'asr_added': asr_added, 'extra_matches': extra_matches}


# ---------------------------------------------------------------------------
# 8. 结果组装、缓存写入与任务状态机
# ---------------------------------------------------------------------------
def _job_progress(key, item, stage, pct, vinfo=None, done=False, error='', extra=None):
    vinfo = vinfo or {}
    name = _title_of(item)[:60]
    try:
        _lyr()._job_set(key, name=name, stage=stage, pct=pct, done=done, error=error or '',
                        mode='智能字幕', video_type=vinfo.get('video_type') or '',
                        video_type_label=vinfo.get('video_type_label') or '')
    except Exception:
        pass
    with _LOCK:
        st = _STATUS.get(key)
        if st is not None:
            st.update({'stage': str(stage), 'pct': round(max(0.0, min(100.0, float(pct))), 1),
                       'done': bool(done), 'error': str(error or ''), 'running': not done})
            if vinfo.get('video_type'):
                st['video_type'] = vinfo.get('video_type')
                st['video_type_label'] = vinfo.get('video_type_label') or ''
            if extra:
                for k, v in extra.items():
                    st[k] = v


def _set_stage(key, stage, pct):
    with _LOCK:
        st = _STATUS.get(key)
        if st is not None:
            st['stage'] = str(stage)
            st['pct'] = round(max(0.0, min(100.0, float(pct))), 1)
            name = st.get('name') or ''
            vt = st.get('video_type') or ''
            vl = st.get('video_type_label') or ''
    # 同步到 _ALIGN_JOBS 时 pct 只升不降以避免 ASR 内部子进度把总体阶段进度拉乱（get_smart_status 会合并实时 ASR 文案）
    try:
        _lyr()._job_set(key, name=name, stage=stage, pct=pct, done=False, error='',
                        video_type=vt, video_type_label=vl)
    except Exception:
        pass


def _rescue_tail_phrase_anchors(base_lines, cand_lines, asr_ns, dur):
    """通用尾部短语锚点救援（纯函数，只用候选原词文本与本曲 ASR 时间，不联网不跑 ASR）：
    当尾部原词长句未进入 base_lines，而其末尾核心词组（>=4 字符）在本曲 ASR 尾段未使用行中单独出现（Whisper 只识别出尾词），
    把该行以真实 ASR 时间插入保持单调。绝不用非 ASR 证据凭空向尾部堆句。"""
    import difflib
    if not base_lines or not cand_lines or not asr_ns or dur <= 0:
        return base_lines
    try:
        out = sorted([[float(x[0]), str(x[1])] for x in base_lines], key=lambda r: r[0])
        used_t = [r[0] for r in out]
        base_norms = set(_norm_match(x[1]) for x in out if _norm_match(x[1]))
        last_t = out[-1][0]
        last_asr_t = max(float(x[0]) for x in asr_ns)
        # 若当前尾句时间已与 ASR 末段人声相差不大（>=0.80 比例覆盖），不额外补尾句
        if last_asr_t > 0 and last_t >= last_asr_t - max(12.0, dur * 0.07):
            return base_lines
        # 按原词顺序从后往前找候选原词末尾最多 4 句未入选行
        cand_clean = [[float(x[0]), str(x[1])] for x in cand_lines if isinstance(x, (list, tuple)) and len(x) >= 2]
        if len(cand_clean) < 8:
            return base_lines
        tail_cands = cand_clean[-4:]
        prev_hi = last_t
        additions = []
        for ct, ctxt in tail_cands:
            cn = _norm_match(ctxt)
            if len(cn) < 4 or cn in base_norms:
                continue
            best_a, best_score = None, 0.0
            for a in asr_ns:
                at = float(a[0])
                an = _norm_match(a[1])
                if len(an) < 3 or at < prev_hi - 4.0 or at > dur - 0.4:
                    continue
                if any(abs(at - ut) < 1.2 for ut in used_t):
                    continue
                # 原词包含短 ASR 词组，或最长公共连续子串 >=4 且覆盖短词主要部分
                sm = difflib.SequenceMatcher(None, cn, an).find_longest_match(0, len(cn), 0, len(an))
                cov_a = sm.size / float(max(1, min(len(cn), len(an))))
                if sm.size >= 4 and cov_a >= 0.65:
                    sc = sm.size + (4.0 if (an in cn or cn in an) else 0.0)
                    if sc > best_score:
                        best_a, best_score = at, sc
            if best_a is not None:
                nt = round(min(dur - 0.3, best_a), 2)
                # 放在单调位置（若与前句太近则不硬插，跳到下一候选）
                after_t = max([r[0] for r in out if r[0] < nt] + [0.0])
                if nt - after_t >= 0.55 or not out:
                    additions.append([nt, ctxt])
                    used_t.append(nt)
                    base_norms.add(cn)
                    prev_hi = nt
        if additions:
            out = sorted(out + additions, key=lambda r: r[0])
            return out
    except Exception:
        return base_lines
    return base_lines


def _finalize_result(item, lines, vinfo, method_note, source='netease', source_name='网易云音乐',
                     match='', cand=None, align_info=None, asr_lang='', extra_fields=None, asr_lines=None):
    key = _item_key(item)
    dur = _lyr()._it_dur(item)
    clean_lines = [[round(float(x[0]), 2), str(x[1])] for x in (lines or []) if x and len(x) >= 2 and str(x[1] or '').strip()]
    align_info = align_info or {}
    scale_v = float(align_info.get('scale', 1.0) or 1.0)
    shift_v = float(align_info.get('shift', 0.0) or 0.0)
    if not align_info.get('scale'):
        scale_v = 1.0

    res = {
        'ok': True,
        'key': key,
        'source': source or 'netease',
        'source_name': source_name or '曲库原词',
        'match': str(match or (cand or {}).get('match') or _title_of(item)),
        'match_note': str(method_note or ''),
        'align_note': str((cand or {}).get('align_note') or align_info.get('note') or method_note or ''),
        'lines': clean_lines,
        'has_time': True,
        'time_ok': True,
        'lyric_ver': _lyr().LYRIC_CACHE_VER,
        'smart_verified': True,
        'verified': True,
        'verified_audio': True,
        'video_type': vinfo.get('video_type') or 'regular_song',
        'video_type_label': vinfo.get('video_type_label') or '',
        'category': vinfo.get('category') or '',
        'category_label': vinfo.get('category_label') or '',
        'needs_lyric': vinfo.get('needs_lyric', True),
        'linewise_aligned': bool(source != 'smart_mix' and source != 'asr_local'),
        'linewise_pending': False,
        'lang_checked': True,
        'asr_lang': asr_lang or '',
        'smart_scale': round(scale_v, 4),
        'smart_shift': round(shift_v, 3),
        'cached': False,
        'ts': time.time(),
    }
    if cand:
        if cand.get('song_id') and source != 'smart_mix':
            res['song_id'] = cand.get('song_id')
        if cand.get('songid_title'):
            res['songid_title'] = cand.get('songid_title')
            res['songid_artist'] = cand.get('songid_artist') or ''
    if extra_fields:
        res.update(extra_fields)
    # W16-L：ASR 语种误听写时按人声跨度线性拟合的标注（不当作精确逐句锚点，可再点按词重打轴）
    if align_info.get('linear_fit'):
        res['cover_linear_fit'] = True
        res['linewise_aligned'] = False
    # W17-L：翻唱/裁剪/剪辑版抽取子集标注（只保留本曲实际唱到的原词句）
    if align_info.get('subset_extracted'):
        res['subset_extracted'] = True
        res['subset_removed'] = int(align_info.get('subset_removed') or align_info.get('dropped') or 0)
        res['linewise_aligned'] = True
    # 现场/改编版标记：曲库原词必须经本曲真人声逐句重锚(live_reanchored)才允许标为已核验，否则打回可疑
    _live_det = bool(is_live_like(item, str(res.get('match') or '') + ' ' + str((cand or {}).get('match') or ''))
                     or align_info.get('live'))
    if _live_det:
        _src_l = str(source or '')
        _live_re = bool(align_info.get('live_reanchored')) or _src_l in ('asr_local', 'asr', 'smart_mix')
        res['live_detected'] = True
        res['live_reanchored'] = bool(_live_re)
        if _src_l in ('netease', 'kugou', 'kuwo', 'migu', 'lrclib') and not _live_re:
            res['smart_verified'] = False
            res['verified'] = False
            res['verified_audio'] = False
            res['time_ok'] = False
            res['timeline_suspect'] = True
            res['live_reanchor_blocked'] = True
            res['match_note'] = (str(res.get('match_note') or '') + '；现场/改编版未取得足够本曲人声锚点，未标为已核验').strip('；')
    # 写入与本曲 ASR 文本的顺序容忍重合度（供缓存体检/横向择优/后续重配判断）
    try:
        if asr_lines is not None and clean_lines:
            res['asr_match'] = round(content_overlap_score(clean_lines, asr_lines), 3)
    except Exception:
        pass
    # 后台重配成功后刷新时间戳与说明，避免沿用旧缓存 ts/match_note
    res['ts'] = time.time()
    if method_note:
        res['match_note'] = str(method_note)

    # W24 终态清洗与未唱尾插句修剪（仅非手动生成路径）：
    # 1) 剔除制作名单/版权/标题头/音符占位行；
    # 2) 当本曲 ASR 已听到该句之后仍远超最后人声结束（>末唱词结束+14s）时剔除尾部未唱原词插句；
    # 3) 强锚点下保留行数明显少于候选原词（人声确认的翻唱/片段子集）时透传 subset_extracted 标记。
    try:
        src_c = str(res.get('source') or '')
        if src_c in ('netease', 'kugou', 'kuwo', 'migu', 'lrclib') and not res.get('manual_aligned') and not res.get('confirmed_by_user'):
            cl2 = lyrmod._clean_credit_lines(res.get('lines') or [], item=item) if hasattr(lyrmod, '_clean_credit_lines') else (res.get('lines') or [])
            if asr_lines and len(asr_lines) >= 4:
                asr_ns = [x for x in asr_lines if isinstance(x, (list, tuple)) and len(x) >= 2 and not _is_stock_asr_text(str(x[1]))]
                if asr_ns:
                    last_v_end = max(min(float(x[2]) if len(x) >= 3 and x[2] else float(x[0]) + 3.5, float(x[0]) + 8.0) for x in asr_ns)
                    asr_cov_to = max(float((extra_fields or {}).get('smart_covered_sec') or 0.0),
                                     float(align_info.get('covered_to') or 0.0), max(float(x[0]) for x in asr_ns) + 4.0)
                    kept_c = []
                    trimmed = 0
                    for lx in cl2:
                        lt_x = float(lx[0])
                        if lt_x > last_v_end + 14.0 and lt_x + 4.0 <= asr_cov_to and lt_x + 6.0 <= dur:
                            trimmed += 1
                            continue
                        kept_c.append(lx)
                    if trimmed > 0 and len(kept_c) >= 6 and len(kept_c) >= int(len(cl2) * 0.5):
                        cl2 = kept_c
                        res['dropped_unvoiced_tail_lines'] = int(trimmed)
                        res['align_note'] = (str(res.get('align_note') or '') + '；剔除 %d 句落在末唱词结束之后的未唱尾插句' % trimmed).strip('；')
            # 尾句短语锚点救援：原词长句被 ASR 只听出末尾短叹词（如长句 …удачи 被听成短句「Удачи!」）导致末句漏排时，
            # 将候选原词尾部的对应句按该真实短叹词的人声时间补回（只取 cand 原词句、不造非原词文本）。
            try:
                cand_ls = list((cand or {}).get('lines') or [])
                if cand_ls and asr_lines:
                    asr_ns2 = [x for x in asr_lines if isinstance(x, (list, tuple)) and len(x) >= 2 and not _is_stock_asr_text(str(x[1]))]
                    cl2 = _rescue_tail_phrase_anchors(cl2, cand_ls, asr_ns2, dur)
            except Exception:
                pass
            if cl2:
                res['lines'] = cl2
            orig_cand_n = len((cand or {}).get('lines') or [])
            conf_a = int(align_info.get('confirmed') or align_info.get('anchors') or 0)
            if not res.get('subset_extracted') and orig_cand_n >= 8 and len(res.get('lines') or []) <= int(orig_cand_n * 0.72) and conf_a >= 4:
                res['subset_extracted'] = True
                res['subset_removed'] = max(0, orig_cand_n - len(res.get('lines') or []))
    except Exception:
        pass

    # 清掉旧注音与旧译文，强制按当前新 lines 重新生成严格等长的 phonetics
    res.pop('phonetics', None)
    res.pop('phon_ver', None)
    res.pop('trans', None)
    lyrmod = _lyr()
    res = lyrmod._finalize_and_cache(key, res, dur, write=False)
    lyrmod._attach_phonetics(res)

    # 尊重并保护用户手动校对/固化结果：生成期间若用户做了 manual_aligned 或 confirmed_by_user，绝不覆盖
    cur_now = lyrmod._read_cache(key)
    if isinstance(cur_now, dict) and (cur_now.get('manual_aligned') or cur_now.get('confirmed_by_user')) and cur_now.get('lines'):
        out_manual = dict(cur_now)
        out_manual['manual_preserved'] = True
        out_manual['confirmed_preserved'] = bool(cur_now.get('confirmed_by_user'))
        out_manual['smart_pending'] = False
        return out_manual

    # 保护已有高覆盖可信缓存（B站原片字幕/用户手动选择等）不被覆盖跨度更低的新结果覆盖；纯音乐判定不拦截
    if isinstance(cur_now, dict) and cur_now.get('lines') and str(res.get('source') or '') != 'instrumental':
        try:
            if should_preserve_existing_cache(cur_now, res.get('lines'), dur, _title_of(item), asr_lines=asr_lines):
                out_keep = dict(cur_now)
                out_keep['cache_guard_preserved'] = True
                out_keep['smart_pending'] = False
                return out_keep
        except Exception:
            pass

    # 常规单曲写缓存前覆盖跨度校验：曲库短版/翻唱片段即使通过前段文本核验也拒绝落盘
    vtype_now = str(vinfo.get('video_type') or 'regular_song')
    src_now = str(res.get('source') or '')
    if src_now in ('netease', 'kugou', 'kuwo', 'migu', 'lrclib'):
        try:
            inst_now = bool(lyrmod._is_instrumental_like(item))
        except Exception:
            inst_now = False
        _cov_ok, _cov_ratio, _cov_why = coverage_guard_ok(
            res.get('lines'), dur, covered_to=float((extra_fields or {}).get('smart_covered_sec') or 0),
            video_type=vtype_now, title=_title_of(item), instrumental=inst_now)
        if not _cov_ok:
            out_bad = dict(res)
            out_bad['ok'] = False
            out_bad['time_ok'] = False
            out_bad['smart_verified'] = False
            out_bad['coverage_guard_blocked'] = True
            out_bad['error'] = _cov_why
            out_bad.pop('phonetics', None)
            out_bad.pop('phon_ver', None)
            return out_bad

    lyrmod._write_cache(key, dict(res, cached=False))
    try:
        _ml().record_artifact('lyric', key, res.get('match') or key, [lyrmod._cache_path(key)],
                              lines_count=len(res.get('lines') or []),
                              extra={'source': res.get('source'), 'label': '智能字幕引擎', 'video_type': res.get('video_type')})
    except Exception:
        pass
    out = dict(res)
    out['cached'] = False
    out['smart_pending'] = False
    return out


def is_reusable_cache(cur, item=None, include_verified_flag=True):
    """供预生成与前台判断缓存能否直接信任的辅助函数。"""
    if not isinstance(cur, dict) or not cur.get('ok') or not isinstance(cur.get('lines'), list):
        return False
    lyrmod = _lyr()
    if (cur.get('manual_aligned') or cur.get('confirmed_by_user')) and cur.get('lines'):
        return True
    if cur.get('source') == 'instrumental' and cur.get('lines') and lyrmod._is_instrumental_like(item):
        return True
    # 现场/改编版未按本曲真人声重锚的缓存（可能沿用原版录音室时间轴）不可直接复用
    try:
        if cache_timeline_health(cur, item):
            return False
    except Exception:
        pass
    if cur.get('time_ok') is False and not cur.get('linewise_aligned'):
        return False
    if cur.get('lyric_ver') not in (None, lyrmod.LYRIC_CACHE_VER) and not cur.get('smart_verified'):
        return False
    if cur.get('smart_verified'):
        return True
    if include_verified_flag and cur.get('verified') is True and cur.get('verified_audio'):
        return True
    # generic_title 下未经过音频核验的曲库 LRC 一律不可信
    if item is not None:
        vi = classify_video(item)
        if vi.get('video_type') == 'generic_title' and cur.get('source') not in ('smart_mix', 'asr_local', 'compilation'):
            return False
    if not include_verified_flag:
        return False
    return False


# ---------------------------------------------------------------------------
# 覆盖跨度门槛与高覆盖缓存保护（纯函数，便于离线测试）
# ---------------------------------------------------------------------------
COVER_MIN_RATIO = 0.65
COVER_LONG_DUR = 420.0
_COVER_SPECIAL_TITLE_RE = re.compile(r'串烧|合集|连唱|组曲|medley|メドレー|盘点|大赏|多首|歌曲集|精选集|混剪', re.I)


def _lines_last_time(lines):
    last = 0.0
    for x in (lines or []):
        if isinstance(x, (list, tuple)) and x:
            try:
                last = max(last, float(x[0]))
            except Exception:
                pass
    return last


def coverage_guard_ok(lines, duration, covered_to=0.0, video_type='regular_song', title='', instrumental=False):
    """常规单曲覆盖跨度门槛：末行时间需覆盖整曲 >=65%，拒绝短版/翻唱片段。

    - 长合集/超长视频（>420s 或标题带串烧/合集）、纯音乐、剪辑/混剪/通用标题等特殊分支保持原逻辑放行。
    - 音频只覆盖部分时长时按 covered_to 作为有效时长（不低于半曲兜底）。
    """
    try:
        dur = float(duration or 0)
    except Exception:
        dur = 0.0
    if dur <= 60.0 or dur > COVER_LONG_DUR:
        return True, 1.0, ''
    if video_type and video_type != 'regular_song':
        return True, 1.0, ''
    if instrumental or _COVER_SPECIAL_TITLE_RE.search(str(title or '')):
        return True, 1.0, ''
    last_t = _lines_last_time(lines)
    try:
        cov = float(covered_to or 0)
    except Exception:
        cov = 0.0
    eff = dur
    if 0 < cov < dur * 0.95:
        eff = max(cov, dur * 0.5)
    ratio = last_t / eff if eff > 0 else 0.0
    if ratio < COVER_MIN_RATIO:
        return False, round(ratio, 3), (
            '歌词末行仅到 %.1fs（有效时长 %.1fs，覆盖率 %.0f%% < %.0f%%），疑似短版/翻唱片段，拒绝采用'
            % (last_t, eff, ratio * 100.0, COVER_MIN_RATIO * 100.0))
    return True, round(ratio, 3), ''


def cache_coverage_health(cur, duration, video_type='regular_song', title='', instrumental=False):
    """缓存命中健康体检：返回问题说明（空串表示健康）。

    常规单曲缓存末行覆盖不足 55% 视为短版/时间轴可疑，即使标了 smart_verified 也要重新匹配。
    手动校对、长合集/超长视频、纯音乐、剪辑/混剪/通用标题分支跳过。
    """
    if not isinstance(cur, dict) or not cur.get('lines'):
        return ''
    if cur.get('manual_aligned'):
        return ''
    try:
        dur = float(duration or 0)
    except Exception:
        dur = 0.0
    if dur <= 60.0 or dur > COVER_LONG_DUR:
        return ''
    if video_type and video_type != 'regular_song':
        return ''
    if cur.get('source') == 'instrumental' or instrumental:
        return ''
    # W17-L：翻唱/裁剪/剪辑版抽取子集只覆盖本曲实际唱到的句段，不按整曲时长卡覆盖率
    if cur.get('subset_extracted') and len(cur.get('lines') or []) >= 4:
        return ''
    if _COVER_SPECIAL_TITLE_RE.search(str(title or '')):
        return ''
    last_t = _lines_last_time(cur.get('lines'))
    if last_t < dur * 0.55:
        return ('当前缓存字幕只覆盖到 %.0fs / 总长 %.0fs（覆盖率 %.0f%%），疑似短版/翻唱片段，已触发重新匹配完整歌词'
                % (last_t, dur, last_t / dur * 100.0))
    return ''


def cache_timeline_health(cur, item=None, duration=0.0, video_type='regular_song', title='', instrumental=False):
    """缓存时间轴健康体检（现场/重打轴专项）：返回问题说明（空串表示健康）。

    - 手动校对 / 用户固化 confirmed_by_user 一律信任，不报问题；
    - 本曲真人人声听写(asr_local/smart_mix)、平台原片字幕(bilibili/bcut)、纯音乐/合集豁免；
    - 现场/改编版（视频标题或候选 match 含 Live/现场/演唱会等）来自网络曲库的缓存，必须带 live_reanchored=True
      （表示已按本曲真实人声逐句重锚），否则视为沿用原版录音室时间轴，交给上层重新生成/重锚；
    - 未取得本曲锚点的重打轴结果(retime_unanchored)视为可疑。
    """
    if not isinstance(cur, dict) or not cur.get('lines'):
        return ''
    if cur.get('manual_aligned') or cur.get('confirmed_by_user'):
        return ''
    src = str(cur.get('source') or '')
    if src in ('instrumental', 'compilation', 'mashup', 'asr_local', 'asr', 'smart_mix', 'bilibili', 'bcut', 'bilibili_orig'):
        return ''
    if cur.get('retime_unanchored'):
        return '此前重打轴未取得本曲逐句真人声锚点，时间轴仍可能是原版时间轴，已触发重新按本曲人声重锚'
    live_like = bool(cur.get('live_detected')) or is_live_like(
        item, (str(cur.get('match') or '') + ' ' + str(cur.get('title') or '') + ' ' + str(title or '')))
    if not live_like:
        return ''
    if cur.get('live_reanchored') is True:
        return ''
    # 兼容旧版真正的逐句人声重锚缓存（linewise DP，带 linewise_info/锚点数）：属于已有正确缓存，保留不误伤
    li = cur.get('linewise_info')
    if isinstance(li, dict) and li.get('applied') and not li.get('degraded'):
        try:
            if int(li.get('anchors') or 0) >= 4 and len(cur.get('lines') or []) >= 6:
                return ''
        except Exception:
            pass
    note_l = str(cur.get('align_note') or '') + ' ' + str(cur.get('match_note') or '')
    if cur.get('linewise_aligned') is True and '逐句打轴' in note_l and '锚点' in note_l and '拟合时间倍率' not in note_l:
        return ''
    return '检测到现场/改编版歌词缓存未按本曲真人声逐句重锚（可能沿用原版录音室时间轴），已触发重新按本曲人声重锚'


def should_preserve_existing_cache(cur, new_lines, duration, title='', asr_lines=None):
    """写缓存前保护：已有高覆盖可信缓存（B站原片字幕/用户手动选择）不被低覆盖候选覆盖。

    - 现有覆盖 >=65% 而新结果 <65%：一律保留现有（防短版回归）。
    - 现有来源为 bilibili/手动选择且覆盖 >=65% 时，新结果覆盖没有明显更高（<现有+10%）也保留现有。
    - 现有歌词与 ASR 文本高度吻合而新候选明显不符时也保留现有（防同名错配/正确 34 句被错歌覆盖）。
    - 手动校对 manual_aligned 始终保护；长合集/纯音乐/纯音乐提示缓存不介入。
    """
    if not isinstance(cur, dict) or not cur.get('lines'):
        return False
    if cur.get('manual_aligned') or cur.get('confirmed_by_user'):
        return True
    try:
        dur = float(duration or 0)
    except Exception:
        dur = 0.0
    if dur <= 60.0 or dur > COVER_LONG_DUR:
        return False
    if cur.get('source') in ('instrumental', 'compilation'):
        return False
    if _COVER_SPECIAL_TITLE_RE.search(str(title or '')) or _COVER_SPECIAL_TITLE_RE.search(str(cur.get('match') or '')):
        return False
    cur_ratio = _lines_last_time(cur.get('lines')) / dur
    new_ratio = _lines_last_time(new_lines) / dur
    if cur_ratio >= COVER_MIN_RATIO and new_ratio < COVER_MIN_RATIO:
        return True
    cur_src = str(cur.get('source') or '')
    if cur_src in ('bilibili', 'bilibili_orig', 'manual', 'manual_edit', 'manual_aligned'):
        if cur_ratio >= COVER_MIN_RATIO and new_ratio < cur_ratio + 0.10:
            return True
    # 内容保护：现有歌词与本曲 ASR 高度吻合，新候选明显对不上时拒绝覆盖
    if asr_lines:
        try:
            cur_c = content_overlap_score(cur.get('lines'), asr_lines)
            new_c = content_overlap_score(new_lines, asr_lines)
            if cur_c >= 0.50 and new_c <= cur_c - 0.22 and new_c < 0.55:
                return True
        except Exception:
            pass
    return False


# ---------------------------------------------------------------------------
# 歌词内容核验 / 语种脚本冲突 / 人声活动与纯音乐判定（纯函数，离线可测）
# ---------------------------------------------------------------------------
_CYR_RE = re.compile(r'[\u0400-\u04ff]')


def _valid_asr_lines(asr_lines):
    """把各种 ASR 行格式规整为 [[t, text, end, norm], ...]，过滤空行/过短噪声。"""
    out = []
    for x in (asr_lines or []):
        if isinstance(x, dict):
            t = x.get('t', x.get('start', 0))
            txt = x.get('text', '')
            e = x.get('end', 0) or 0
        elif isinstance(x, (list, tuple)) and len(x) >= 2:
            t, txt = x[0], x[1]
            e = x[2] if len(x) >= 3 and x[2] else 0
        else:
            continue
        try:
            tt = float(t or 0)
        except Exception:
            continue
        s = str(txt or '').strip()
        ns = _norm_match(s)
        if len(ns) < 2:
            continue
        try:
            ee = float(e or 0)
        except Exception:
            ee = 0.0
        if ee <= tt:
            ee = tt + max(1.0, len(ns) * 0.28)
        out.append([round(max(0.0, tt), 2), s, round(ee, 2), ns])
    return out


def _script_counts_all(text):
    """统计假名/汉字/谚文/拉丁/西里尔字符数（用于语种脚本冲突判定）。"""
    s = str(text or '')
    kana, han, hangul, lat = _count_scripts(s)
    cyr = len(_CYR_RE.findall(s))
    return kana, han, hangul, lat, cyr


def lyrics_script_mismatch(lines, asr_lines, item=None, probe=None):
    """检测候选歌词与 ASR 文本的明显中英/拉丁冲突（带 p 置信度、器乐前奏、中文歌名保护）。"""
    if isinstance(lines, dict):
        lines = lines.get('lines') or []
    if isinstance(asr_lines, dict):
        asr_lines = asr_lines.get('lines') or []
    c_txt = ' '.join(str(x[1] if isinstance(x, (list, tuple)) and len(x) >= 2 else (x.get('text') if isinstance(x, dict) else '')) for x in (lines or []))
    if len(c_txt.strip()) < 4:
        return False, ''
    ck, ch, cha, cl, cc = _script_counts_all(c_txt)
    if cc >= 10 and cc >= max(ck + ch + cl, 1) * 0.35:
        return False, ''
    if cha >= 10 and cha >= max(ck + ch + cl, 1) * 0.35:
        return False, ''
    try:
        _cf, _why = _lyr().asr_script_conflict(lines, asr_lines, '', item=item, probe=probe)
    except Exception:
        _cf, _why = False, ''
    if _cf:
        return True, (_why or '候选歌词与音频语系不符') + '，判定语种错配拒用'
    return False, ''


def content_overlap_score(lines, asr_lines):
    """顺序容忍的歌词-ASR 文本重合度（0~1）。

    逐条 ASR 文本在候选单句或相邻两句合并文本里找最佳局部匹配（不要求候选顺序与音频一致），
    兼顾「命中句占比」与「命中字符占比」，用于防同名不同歌错配与候选横向比较。
    """
    if isinstance(lines, dict):
        lines = lines.get('lines') or []
    cand = []
    for x in (lines or []):
        if isinstance(x, dict):
            txt = x.get('text', '')
        elif isinstance(x, (list, tuple)) and len(x) >= 2:
            txt = x[1]
        else:
            continue
        ns = _norm_match(txt)
        if len(ns) >= 2:
            cand.append(ns)
    if not cand:
        return 0.0
    units = []
    for i, cn in enumerate(cand):
        units.append(cn)
        if i + 1 < len(cand) and len(cn) + len(cand[i + 1]) <= 80:
            units.append(cn + cand[i + 1])
    rows = [r for r in _valid_asr_lines(asr_lines)
            if not _is_stock_asr_text(r[1]) and not _MUSIC_ONLY_RE.match(r[1])]
    if not rows:
        return 0.0
    total_n = 0
    hit_n = 0.0
    char_total = 0
    char_hit = 0.0
    for _t, _raw, _e, an in rows:
        w = max(1, len(an))
        char_total += w
        total_n += 1
        best_m, best_cov, best_sc = 0, 0.0, 0.0
        la = len(an)
        for un in units:
            lu = len(un)
            if not lu or min(la, lu) / float(max(la, lu)) < 0.18:
                continue
            sc, m, cov = _text_match(an, un)
            if cov > best_cov or (cov == best_cov and sc > best_sc):
                best_m, best_cov, best_sc = m, cov, sc
        if (best_m >= 2 and best_cov >= 0.38) or (best_sc >= 0.48 and best_m >= 3):
            hit_n += 1
            char_hit += min(best_m, w)
    hit_ratio = hit_n / float(max(1, total_n))
    char_cov = char_hit / float(max(1, char_total))
    return round(max(hit_ratio, 0.5 * hit_ratio + 0.5 * char_cov), 3)


def pick_candidate_by_content(entries, rank_key='rank', content_key='content', min_gap=0.20, min_best=0.45):
    """候选横向择优：若某候选与 ASR 内容重合显著低于另一候选，则即使标题/来源分更高也不选它。

    entries 为 dict 列表（含 rank 与 content 两个数值字段）；返回应选中的下标。
    """
    seq = list(entries or [])
    if not seq:
        return -1
    best_i = 0
    best_r = -1e18
    for i, it in enumerate(seq):
        try:
            r = float(it.get(rank_key) or 0)
        except Exception:
            r = 0.0
        if r > best_r:
            best_r, best_i = r, i
    max_c = 0.0
    for it in seq:
        try:
            max_c = max(max_c, float(it.get(content_key) or 0))
        except Exception:
            pass
    if max_c < min_best:
        return best_i
    try:
        best_rank_c = float(seq[best_i].get(content_key) or 0)
    except Exception:
        best_rank_c = 0.0
    if best_rank_c >= max_c - 0.06 or (max_c - best_rank_c) < min_gap:
        return best_i
    pick, pick_rank = -1, -1e18
    for i, it in enumerate(seq):
        try:
            c = float(it.get(content_key) or 0)
            r = float(it.get(rank_key) or 0)
        except Exception:
            continue
        if c >= max_c - 0.06 and r > pick_rank:
            pick, pick_rank = i, r
    return pick if pick >= 0 else best_i


def asr_vocal_stats(asr_lines, duration=0.0):
    """统计 ASR 有效人声活动：句数/字数/首末时间/跨度/覆盖比例（纯函数）。"""
    try:
        dur = float(duration or 0)
    except Exception:
        dur = 0.0
    rows = [r for r in _valid_asr_lines(asr_lines)
            if not _is_stock_asr_text(r[1]) and not _MUSIC_ONLY_RE.match(r[1])]
    n = len(rows)
    chars = sum(len(r[3]) for r in rows)
    if not rows:
        return {'lines': 0, 'chars': 0, 'first': 0.0, 'last': 0.0, 'span': 0.0,
                'last_ratio': 0.0, 'span_ratio': 0.0, 'duration': dur}
    first = min(r[0] for r in rows)
    last = max(r[2] for r in rows)
    span = max(0.0, last - first)
    return {
        'lines': n, 'chars': chars, 'first': round(first, 2), 'last': round(last, 2),
        'span': round(span, 2),
        'last_ratio': round(last / dur, 3) if dur > 0 else 0.0,
        'span_ratio': round(span / dur, 3) if dur > 0 else 0.0,
        'duration': dur,
    }


def asr_vocal_coverage_ok(asr_lines, duration, min_lines=4, min_chars=18):
    """判断 ASR 人声是否覆盖足够长度：短文本/仅前奏/仅铃声段返回 (False, 原因)。"""
    st = asr_vocal_stats(asr_lines, duration)
    dur = st['duration']
    if st['lines'] <= 0:
        return False, '未识别到有效人声唱词'
    if dur > 90.0:
        if st['lines'] < min_lines or st['chars'] < min_chars:
            return False, ('识别文本过短（%d 句/%d 字），疑似仅前奏/铃声片段'
                           % (st['lines'], st['chars']))
        if st['last_ratio'] < 0.42 or st['span_ratio'] < 0.28:
            return False, ('识别人声仅覆盖 %.0fs~%.0fs（占全曲 %.0f%%），疑似仅前奏/铃声片段'
                           % (st['first'], st['last'], st['span_ratio'] * 100.0))
    else:
        if st['lines'] < 2 or st['chars'] < 8:
            return False, '识别文本过短（%d 句/%d 字）' % (st['lines'], st['chars'])
    return True, ''


def instrumental_verdict(asr_lines, duration, title_inst_like=False, min_lines=4, min_chars=18):
    """综合人声活动持续度/歌词跨度判定纯音乐，而不是仅凭 ASR 无词或语种误判。

    返回 (verdict, reason)：
    - instrumental：标题确属纯音乐特征且无/仅零星短促人声；
    - vocal：检出持续人声（即便语种与标题不符/多语种误识别，也不能判纯音乐）；
    - uncertain_short：人声太短只覆盖前奏/铃声，不能判为完整歌词完成；
    - uncertain_no_vocal：无有效人声但标题也不像纯音乐，继续搜索候选/识别。
    """
    st = asr_vocal_stats(asr_lines, duration)
    dur = st['duration']
    if st['lines'] <= 0:
        if title_inst_like:
            return 'instrumental', '标题符合纯音乐特征且音频未检出有效人声唱词'
        return 'uncertain_no_vocal', '音频未识别到有效唱词，但标题不足以判定纯音乐，继续尝试候选/识别'
    if title_inst_like:
        short_vocal = (st['lines'] < min_lines and st['chars'] < min_chars
                       and (st['span_ratio'] < 0.25 if dur > 0 else True))
        if short_vocal:
            return 'instrumental', ('标题符合纯音乐特征，音频仅检出零星短片段（%d 句/%d 字）'
                                    % (st['lines'], st['chars']))
    if dur > 90.0:
        if st['lines'] <= 3 or st['chars'] < 10 or st['last_ratio'] < 0.35:
            return 'uncertain_short', ('识别人声过短或仅覆盖前段（%d 句/%d 字，末句 %.0fs/%.0fs），不能判为完整歌词或纯音乐'
                                       % (st['lines'], st['chars'], st['last'], dur))
    elif st['lines'] < 2:
        return 'uncertain_short', '识别人声过短（%d 句）' % st['lines']
    return 'vocal', '检出持续人声（%d 句/%d 字，跨度 %.0fs）' % (st['lines'], st['chars'], st['span'])


def cache_content_health(cur, asr_lines, duration=0.0, title='', video_type='regular_song', instrumental=False):
    """缓存内容健康体检：返回问题说明（空串表示健康）。

    命中以下情况时标记可疑并触发后台重配（不把错词当定稿）：
    - 缓存标注的 asr_match 很低（<25%）；
    - 缓存缺失 asr_match 且歌词内容与本机 ASR 文本实测重合 <30%（同名错配/错歌）；
    - 标注重合不低但实测内容重合 <20%（旧缓存过期/张冠李戴）。
    手动校对、纯音乐/合集、平台字幕高覆盖、特殊标题、非中英日脚本（俄语等）豁免。
    """
    if not isinstance(cur, dict) or not cur.get('lines'):
        return ''
    if cur.get('manual_aligned'):
        return ''
    src = str(cur.get('source') or '')
    # W13：多歌混剪（原词抽取+逐字打轴）由 mashup_lyric 负责核验，ASR 可能为跨语种空耳，不据此判内容错配
    if src in ('instrumental', 'compilation', 'mashup') or cur.get('mashup') or instrumental:
        return ''
    if _COVER_SPECIAL_TITLE_RE.search(str(title or '')) or _COVER_SPECIAL_TITLE_RE.search(str(cur.get('match') or '')):
        return ''
    rows = [r for r in _valid_asr_lines(asr_lines)
            if not _is_stock_asr_text(r[1]) and not _MUSIC_ONLY_RE.match(r[1])]
    if len(rows) < 4 or sum(len(r[3]) for r in rows) < 20:
        return ''
    try:
        dur = float(duration or 0)
    except Exception:
        dur = 0.0
    # 平台字幕与本曲同音频源：高覆盖时豁免
    if src in ('bilibili', 'bilibili_orig', 'bcut'):
        if dur <= 0 or _lines_last_time(cur.get('lines')) >= dur * 0.65:
            return ''
    asr_pairs = [[r[0], r[1]] for r in rows]
    try:
        mismatch, _mr = lyrics_script_mismatch(cur.get('lines'), asr_pairs, item=locals().get('item'))
    except Exception:
        mismatch = False
    if mismatch:
        return ''
    c_txt = ' '.join(str(x[1]) for x in (cur.get('lines') or [])
                     if isinstance(x, (list, tuple)) and len(x) >= 2)
    ck, ch, cha, cl, cc = _script_counts_all(c_txt)
    if cc >= 10 or cha >= 10:
        return ''
    stored_v = None
    try:
        if cur.get('asr_match') is not None and str(cur.get('asr_match')) != '':
            stored_v = float(cur.get('asr_match'))
    except Exception:
        stored_v = None
    overlap = content_overlap_score(cur.get('lines'), asr_pairs)
    if stored_v is not None and stored_v < 0.25:
        return ('当前缓存标注的识别文本重合率仅 %.0f%%（疑似同名错配/错歌），已触发重新匹配'
                % (stored_v * 100.0))
    if stored_v is None:
        if overlap < 0.30:
            return ('当前缓存歌词与本曲音频识别文本实测重合仅 %.0f%%（疑似同名错配/错歌），已触发重新匹配'
                    % (overlap * 100.0))
    elif overlap < 0.20:
        return ('当前缓存标注重合率 %.0f%%，但与本曲音频识别文本实测仅 %.0f%%（疑似错配/旧缓存过期），已触发重新匹配'
                % (stored_v * 100.0, overlap * 100.0))
    return ''


def should_retry_global_reorder(al, content_ratio, orig_n=0, kept_n=0):
    """候选歌词文本顺序与音频顺序不一致（锚点少/确认率低）但内容重合高时，是否改用全局重排再对齐。"""
    try:
        content = float(content_ratio or 0)
    except Exception:
        content = 0.0
    if content < 0.45:
        return False
    if not isinstance(al, dict):
        return False
    try:
        conf = int(al.get('confirmed') or 0)
        cov = float(al.get('asr_coverage') or 0)
        anchors = int(al.get('anchors') or 0)
    except Exception:
        return False
    orig_n = int(orig_n or 0)
    kept_n = int(kept_n or 0)
    if orig_n >= 6 and kept_n < max(6, int(orig_n * 0.6)):
        return True
    if anchors < 3 or cov < 0.42 or (orig_n >= 6 and conf < max(3, int(orig_n * 0.35))):
        return True
    return False


def _need_cluster_fill(base_lines, asr_clean, dur, target_end=0.0):
    """判断主候选是否遗漏了 ASR 中明显连续唱段（漏句补全用；常规单曲也生效，不再仅限 >400s）。"""
    try:
        clusters = _find_uncovered_asr_clusters(asr_clean, base_lines)
    except Exception:
        return False, []
    sig = []
    for cl in clusters:
        try:
            chars = sum(len(_norm_match(x[1])) for x in cl)
            end_v = float(cl[-1][2]) if len(cl[-1]) >= 3 and cl[-1][2] else float(cl[-1][0]) + 2.0
            span = end_v - float(cl[0][0])
        except Exception:
            continue
        if (len(cl) >= 3 and chars >= 12 and span >= 4.0) or (len(cl) >= 4 and chars >= 16):
            sig.append(cl)
    if not sig:
        return False, []
    # 候选句数已接近 ASR 句数时视为完整词轴，不轻易用 ASR 文本补句（防把识别错字混进干净原词）
    try:
        if asr_clean and len(base_lines or []) >= len(asr_clean) * 0.88:
            return False, []
    except Exception:
        pass
    try:
        d = float(dur or 0)
    except Exception:
        d = 0.0
    if 0 < d <= 60.0:
        return False, []
    return True, sig


# ---------------------------------------------------------------------------
# 9. 策略主体：A 规整单曲 / B 剪辑变速 / C 混合拼接 / 通用音频兜底
# ---------------------------------------------------------------------------
def _restore_dropped_candidate_lines(cand_lines, al, dur=0.0):
    """W15-A：把音频核验通过、但逐句锚点未覆盖而被对齐阶段丢掉的候选原句补回（原文不改）。

    仅按原候选时间轴做整体线性变换（scale/shift）回填未确认句；已确认句保持逐句锚点时间。
    用于《海阔天空》AI 翻唱等「前半句可核验、后半 ASR 语种误判/空耳导致丢句」场景，避免整首被误判成短版淘汰。
    返回 (merged_lines, restored_count)。
    """
    try:
        scale = float(al.get('scale') or 1.0) or 1.0
        shift = float(al.get('shift') or 0.0) or 0.0
    except Exception:
        scale, shift = 1.0, 0.0
    orig = []
    for x in (cand_lines or []):
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        try:
            t = float(x[0])
        except Exception:
            continue
        txt = str(x[1] or '').strip()
        if txt:
            orig.append([t, txt])
    al_lines = []
    for x in (al.get('lines') or []):
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        try:
            t = float(x[0])
        except Exception:
            continue
        txt = str(x[1] or '').strip()
        if txt:
            al_lines.append([t, txt])
    used_orig = set()
    merged = []
    orig_norm = [_norm_match(o[1]) for o in orig]
    for t, txt in al_lines:
        nt = _norm_match(txt)
        best_i, best_score = -1, -1e18
        for i, (ot, otxt) in enumerate(orig):
            if i in used_orig:
                continue
            if orig_norm[i] == nt:
                # 同句可能在副歌重复出现：选时间最接近当前锚点时间的未使用原句
                sc = -abs((ot * scale + shift) - t)
                if sc > best_score:
                    best_score, best_i = sc, i
        if best_i >= 0:
            used_orig.add(best_i)
        merged.append([round(float(t), 2), txt])
    added = 0
    for i, (ot, otxt) in enumerate(orig):
        if i in used_orig:
            continue
        try:
            if _lyr()._is_credit_line(otxt):
                continue
        except Exception:
            pass
        t = ot * scale + shift
        if t < 0:
            t = 0.0
        if dur and t > float(dur) + 1.0:
            continue
        merged.append([round(t, 2), otxt])
        added += 1
    merged.sort(key=lambda r: (r[0], r[1]))
    out, seen = [], set()
    for t, txt in merged:
        sig = (round(float(t), 1), txt)
        if sig in seen:
            continue
        seen.add(sig)
        out.append([round(float(t), 2), txt])
    return out, added


def _best_aligned_candidate(item, candidates, asr_clean_data, probe_asr, budget='balanced',
                            manual_fast=False, max_eval=3, allow_partial=False):
    """对候选 LRC 先做文本核验，再挑前 max_eval 个做逐字对轴，返回按综合质量排序的评估列表。"""
    fast_mode = manual_fast or budget == 'fast'
    max_eval = max(1, min(int(max_eval), 2 if fast_mode else max_eval))
    # 常规单曲覆盖门槛所需上下文（剪辑/混剪等 allow_partial 分支不启用硬门槛）
    dur_guard = 0.0
    vtype_guard = 'regular_song'
    inst_guard = False
    cov_to_guard = 0.0
    try:
        dur_guard = float(_lyr()._it_dur(item) or 0)
        vtype_guard = classify_video(item).get('video_type') or 'regular_song'
        inst_guard = bool(_lyr()._is_instrumental_like(item))
        if isinstance(asr_clean_data, dict):
            cov_to_guard = float(asr_clean_data.get('covered_to') or 0)
    except Exception:
        pass
    title_guard = _title_of(item)
    full_asr = []
    if isinstance(asr_clean_data, dict):
        full_asr = asr_clean_data.get('lines') or []
    asr_strong = False
    try:
        _asr_rows = _valid_asr_lines(full_asr)
        asr_strong = (len(_asr_rows) >= 6 and sum(len(x[3]) for x in _asr_rows) >= 24)
    except Exception:
        asr_strong = False
    seen = set()
    scored = []
    _lyrmod = _lyr()
    for cand in (candidates or []):
        if not cand or not cand.get('lines'):
            continue
        sig = (str(cand.get('song_id') or ''), tuple(x[1] for x in cand['lines'][:8]))
        sig2 = tuple(x[1] for x in cand['lines'][:10])
        if sig in seen or sig2 in seen:
            continue
        seen.add(sig)
        seen.add(sig2)
        # W16-L：ASR 语种误听写容错（俄语原词被写成波兰/拉丁音译、日语原词被写成韩语等）：
        # 此时内容核验不适用，改走「歌名相关 + 时长覆盖 + 人声跨度线性拟合」分支；歌名不相关的错歌仍淘汰。
        _unrel, _unrel_why = False, ''
        if asr_strong:
            try:
                _unrel, _unrel_why = _lyrmod.asr_lang_mismatch(cand['lines'], full_asr, item)
            except Exception:
                _unrel, _unrel_why = False, ''
        if _unrel and not allow_partial:
            _cand_nm = str(cand.get('match') or cand.get('song_name') or cand.get('name') or '')
            _nm_ok, _nm_ns = False, 0.0
            _cand_aliases = (cand.get('aliases') or cand.get('alias') or cand.get('tns') or [])
            if isinstance(_cand_aliases, str):
                _cand_aliases = [_cand_aliases]
            try:
                _nm_ok, _nm_ns = _lyrmod.song_name_relevant(_cand_nm, item, queries=None, cand=None, min_ns=24.0,
                                                            extra_names=_cand_aliases)
            except Exception:
                _nm_ok, _nm_ns = False, 0.0
            if not _nm_ok:
                continue
            if 60.0 < dur_guard <= COVER_LONG_DUR:
                _eff_d = dur_guard
                if 0 < cov_to_guard < dur_guard * 0.95:
                    _eff_d = max(cov_to_guard, dur_guard * 0.5)
                if _eff_d > 0 and (_lines_last_time(cand.get('lines')) / _eff_d) < COVER_MIN_RATIO - 0.02:
                    continue
            ver_u = VerifyResult({'ok': True, 'inconclusive': True, 'score': 0.0, 'char_cov': 0.0,
                                  'hit_count': 0, 'hit_ratio': 0.0, 'asr_count': len(full_asr),
                                  'lang_conflict': False, 'asr_lang': '', 'asr_lang_mismatch': True,
                                  'lang_unreliable': True, 'lang_unrel_why': _unrel_why,
                                  'full_content': 0.0,
                                  'reason': 'ASR 语种误听写（%s），内容核验不适用，改按歌名相关 + 人声跨度线性拟合' % _unrel_why})
            _pre = 20.0 + min(12.0, float(cand.get('score') or 0) * 0.08) + _nm_ns * 0.4
            scored.append((_pre, cand, ver_u))
            continue
        # 语种/脚本明显冲突（带置信度/器乐前奏守卫）
        try:
            _sm, _sm_reason = lyrics_script_mismatch(cand['lines'], full_asr, item=item, probe=probe_asr)
        except Exception:
            _sm = False
        if _sm:
            continue
        ver = verify_candidate_with_audio(item, cand['lines'], probe_asr)
        try:
            full_content = content_overlap_score(cand['lines'], full_asr) if asr_strong else 0.0
        except Exception:
            full_content = 0.0
        # 同名不同歌硬门槛：全曲 ASR 文本重合极低的候选取缔（即使前 62s 探针碰巧过了松阈值）
        # W18-L：若 ASR 本身大面积错词/混排，但标题歌名强相关且开头探针有 >=4 句实质重合（强本地核验），
        # 不因整曲文本重合低而误杀正确原词。
        _strong_local = False
        if ver.get('ok'):
            try:
                _cnm_v = str(cand.get('match') or cand.get('song_name') or cand.get('name') or '')
                _cal_v = cand.get('aliases') or cand.get('alias') or cand.get('tns') or []
                if isinstance(_cal_v, str):
                    _cal_v = [_cal_v]
                _nv_ok, _nv_ns = _lyrmod.song_name_relevant(_cnm_v, item, extra_names=_cal_v, min_ns=26.0)
            except Exception:
                _nv_ok, _nv_ns = False, 0.0
            _strong_local = bool(_nv_ok and float(ver.get('char_cov') or 0) >= 0.32
                                 and int(ver.get('hit_count') or 0) >= 4
                                 and int(ver.get('asr_count') or 0) >= 4)
        if asr_strong and not allow_partial and full_content < 0.20 and not _strong_local:
            continue
        partial_ok = allow_partial and (int(ver.get('hit_count') or 0) >= 3 and float(ver.get('char_cov') or 0) >= 0.12)
        if ver.get('ok') or partial_ok:
            pre_rank = float(ver.get('char_cov') or 0) * 100.0 + float(ver.get('hit_ratio') or 0) * 25.0
            if cand.get('from_songid'):
                pre_rank += 6.0
            pre_rank += min(12.0, float(cand.get('score') or 0) * 0.08)
            if asr_strong:
                pre_rank += full_content * 140.0
            # 短版/片段候选重罚，排序时优先完整覆盖版本（allow_partial 的剪辑/混剪分支不罚）
            if not allow_partial and 60.0 < dur_guard <= COVER_LONG_DUR:
                _eff_d = dur_guard
                if 0 < cov_to_guard < dur_guard * 0.95:
                    _eff_d = max(cov_to_guard, dur_guard * 0.5)
                if _eff_d > 0 and (_lines_last_time(cand.get('lines')) / _eff_d) < COVER_MIN_RATIO - 0.02:
                    pre_rank -= 60.0
            ver_full = VerifyResult(dict(ver, full_content=round(full_content, 3)))
            scored.append((pre_rank, cand, ver_full))
    scored.sort(key=lambda x: (-x[0], -float((x[2] or {}).get('char_cov') or 0)))
    evaluated = []
    title_live_guard = is_live_like(item, title_guard)
    for pre_rank, cand, ver in scored[:max_eval]:
        _cand_unrel = bool(ver.get('lang_unreliable'))
        # 现场版识别：视频标题或候选 match/歌名任一含 Live/现场/演唱会等 → 严格按本曲真人声逐句重锚，禁用原版时间轴兜底
        _cand_match = str(cand.get('match') or cand.get('song_name') or '') + ' ' + str(cand.get('title') or '')
        cand_live = bool(title_live_guard or is_live_like(item, _cand_match) or cand.get('live'))
        if _cand_unrel:
            _fl, _fs, _fsh, _finfo = _lyrmod.fit_lines_to_vocal_span(
                cand['lines'], (asr_clean_data.get('lines') if isinstance(asr_clean_data, dict) else None) or full_asr, dur_guard)
            al = {'ok': bool(_finfo.get('applied') and _fl), 'lines': _fl or [], 'scale': _fs, 'shift': _fsh,
                  'anchors': int(_finfo.get('vocal_lines') or 0), 'confirmed': len(_fl or []), 'confirmed_ratio': 1.0,
                  'dropped': 0, 'asr_coverage': 1.0, 'linear_fit': True, 'live_reanchored': bool(cand_live),
                  'note': ('ASR 语种误听写（%s）；按本曲人声段 %.1f~%.1fs 线性拟合原词时间轴（倍率 %.3f 偏移 %+.2fs，可点按词重打轴校准）'
                           % (ver.get('lang_unrel_why') or '', float(_finfo.get('vocal_first') or 0.0),
                              float(_finfo.get('vocal_last') or 0.0), _fs, _fsh))}
        else:
            al = align_lrc_to_audio(cand['lines'], asr_clean_data, item, None,
                                    drop_unmatched=False, global_reorder=bool(cand_live), keep_interpolated=True,
                                    live=bool(cand_live))
        orig_n = len(cand.get('lines') or [])
        kept_n = len(al.get('lines') or [])
        conf_n = int(al.get('confirmed') or 0)
        conf_ratio = float(al.get('confirmed_ratio') if al.get('confirmed_ratio') is not None else (conf_n / float(max(1, orig_n))))
        char_cov = float(ver.get('char_cov') or 0)
        full_content = float(ver.get('full_content') or 0)
        # W17-L：同语种 ASR 听写大面积错词（如《攻击战》韩语 ASR 把原词听成近音错词）：探针核验通过、歌名(含别名)强相关、
        # 原词与听写重合度偏低导致逐字锚点/确认率不足时，改按本曲人声跨度线性拟合原词时间轴，不因锚点门槛把正确原词整首否决。
        if (not _cand_unrel) and (not cand_live) and (not al.get('subset_extracted')) and ver.get('ok'):
            try:
                _cand_nm_p = str(cand.get('match') or cand.get('song_name') or '')
                _al_p = cand.get('aliases') or cand.get('alias') or cand.get('tns') or []
                if isinstance(_al_p, str):
                    _al_p = [_al_p]
                _tok_p, _tns_p = _lyrmod.song_name_relevant(_cand_nm_p, item, extra_names=_al_p, min_ns=30.0)
            except Exception:
                _tok_p, _tns_p = False, 0.0
            _partial_misheard = bool(_tok_p and float(ver.get('char_cov') or 0) >= 0.25
                                     and int(ver.get('hit_count') or 0) >= 3 and 0.22 <= full_content <= 0.58)
            if _partial_misheard and (conf_n < 4 or kept_n < max(6, int(orig_n * 0.5)) or char_cov < 0.38 or conf_ratio < 0.30):
                try:
                    _flp, _fsp, _fshp, _finfop = _lyrmod.fit_lines_to_vocal_span(
                        cand['lines'], (asr_clean_data.get('lines') if isinstance(asr_clean_data, dict) else None) or full_asr, dur_guard)
                except Exception:
                    _flp, _fsp, _fshp, _finfop = None, 1.0, 0.0, {}
                _fit_ok = bool(_finfop.get('applied') and _flp)
                if _fit_ok:
                    try:
                        _cf_ok, _cf_r, _cf_w = coverage_guard_ok(
                            _flp, dur_guard, covered_to=cov_to_guard, video_type=vtype_guard,
                            title=title_guard, instrumental=inst_guard)
                        if not _cf_ok:
                            _fit_ok = False
                    except Exception:
                        pass
                if _fit_ok:
                    al = {'ok': True, 'lines': _flp, 'scale': _fsp, 'shift': _fshp,
                          'anchors': int(_finfop.get('vocal_lines') or 0), 'confirmed': len(_flp),
                          'confirmed_ratio': 1.0, 'dropped': 0, 'asr_coverage': 1.0,
                          'linear_fit': True, 'live_reanchored': False, 'studio_reused': False,
                          'partial_asr_fit': True,
                          'note': ('ASR 同语种听写部分错词（原词与听写重合 %.0f%%）；按本曲人声段 %.1f~%.1fs 线性拟合原词时间轴（倍率 %.3f 偏移 %+.2fs，可点按词重打轴校准）'
                                   % (full_content * 100.0, float(_finfop.get('vocal_first') or 0.0),
                                      float(_finfop.get('vocal_last') or 0.0), _fsp, _fshp))}
                    kept_n = len(_flp)
                    conf_n = kept_n
                    conf_ratio = 1.0
                    char_cov = max(char_cov, 0.38)
        # 文本顺序与音频不一致但内容高度吻合时，保守重试一次全局重排对齐，避免少量重排导致整串错位
        if (not allow_partial and not _cand_unrel and not al.get('subset_extracted')
                and should_retry_global_reorder(al, full_content, orig_n, kept_n)):
            try:
                al2 = align_lrc_to_audio(cand['lines'], asr_clean_data, item, None,
                                         drop_unmatched=False, global_reorder=True, keep_interpolated=True,
                                         live=bool(cand_live))
                if (al2.get('ok') and al2.get('lines')
                        and (int(al2.get('confirmed') or 0) > conf_n
                             or float(al2.get('asr_coverage') or 0) > float(al.get('asr_coverage') or 0) + 0.06)):
                    al = al2
                    kept_n = len(al.get('lines') or [])
                    conf_n = int(al.get('confirmed') or 0)
                    conf_ratio = float(al.get('confirmed_ratio') if al.get('confirmed_ratio') is not None else (conf_n / float(max(1, orig_n))))
                    ver = VerifyResult(dict(ver, order_reordered=True))
            except Exception:
                pass
        # 翻唱/裁剪/剪辑版抽取模式：输出句数为原词子集（可能远少于一半），但必须是真实人声确认的句子
        _is_subset = bool(al.get('subset_extracted'))
        # 现场/改编版硬门槛：必须真正取得本曲逐句人声锚点（live_reanchored），未确认/沿用原版时间轴的一律淘汰
        if cand_live and not allow_partial and not _cand_unrel and not _is_subset:
            _min_conf = 3 if orig_n < 6 else max(4, int(round(orig_n * 0.30)))
            _min_kept = 3 if orig_n < 6 else max(4, int(round(orig_n * 0.35)))
            if ((not al.get('ok')) or (not al.get('live_reanchored')) or al.get('studio_reused')
                    or int(al.get('anchors') or 0) < 3 or conf_n < _min_conf or kept_n < _min_kept):
                continue
        # 非混剪/非分段整曲模式必须满足最低人声确认与保留比例：拒绝「73句只留9句、1锚点、重合34%」式假核验
        if _is_subset:
            if kept_n < 4 or int(al.get('confirmed') or 0) < 4 or conf_ratio < 0.20:
                continue
        elif (not allow_partial and not _cand_unrel and orig_n >= 6
                and (conf_n < 4 or kept_n < max(6, int(orig_n * 0.5)) or char_cov < 0.38 or conf_ratio < 0.30)):
            continue
        if _cand_unrel and not allow_partial:
            if (not al.get('ok')) or (not al.get('lines')):
                continue
        # 常规单曲覆盖跨度硬门槛：对轴后末行仍未覆盖整曲合理比例，拒绝短版/翻唱片段候选
        # W15-A：候选已通过音频内容核验且原词本身覆盖整曲，但逐句对齐因 ASR 后段语种误判/空耳丢了句时，
        # 按原词时间轴（scale/shift）补回未确认句再判覆盖，不把核验通过的长词误当短版淘汰（《海阔天空》案例）；
        # 未通过内容核验的错歌/真短版仍按原逻辑淘汰，不放松任何文本匹配门槛。
        # W17-L：翻唱/裁剪/剪辑版抽取模式（subset_extracted）本身就是按本曲人声定位的子集，末行覆盖整曲人声即可，不按整首原词时长卡。
        if not allow_partial and not _is_subset:
            _cov_ok, _cov_ratio, _cov_reason = coverage_guard_ok(
                al.get('lines'), dur_guard, covered_to=cov_to_guard, video_type=vtype_guard,
                title=title_guard, instrumental=inst_guard)
            if not _cov_ok and not cand_live and dur_guard > 60.0 and orig_n >= 6:
                try:
                    _strong_ver = bool(ver.get('ok') and float(ver.get('char_cov') or 0) >= 0.45
                                       and int(ver.get('hit_count') or 0) >= 5 and full_content >= 0.30)
                    _orig_ok = False
                    if _strong_ver:
                        _orig_ok, _orig_ratio, _orig_why = coverage_guard_ok(
                            cand.get('lines'), dur_guard, covered_to=cov_to_guard, video_type=vtype_guard,
                            title=title_guard, instrumental=inst_guard)
                    if _strong_ver and _orig_ok:
                        _merged, _added = _restore_dropped_candidate_lines(cand.get('lines'), al, dur_guard)
                        if _added > 0 and _merged:
                            _m_ok, _m_ratio, _m_why = coverage_guard_ok(
                                _merged, dur_guard, covered_to=cov_to_guard, video_type=vtype_guard,
                                title=title_guard, instrumental=inst_guard)
                            if _m_ok:
                                al = dict(al)
                                al['lines'] = _merged
                                al['coverage_restored'] = _added
                                try:
                                    al['note'] = ((al.get('note') or '') + '；逐句锚点未覆盖的后段保留原词时间轴并按 %+0.1fs 整体偏移校准（补回 %d 句，仍覆盖整曲）'
                                                  % (float(al.get('shift') or 0.0), _added)).strip('；')
                                except Exception:
                                    pass
                                kept_n = len(_merged)
                                _cov_ok = True
                except Exception:
                    pass
            if not _cov_ok:
                continue
        if al.get('ok') and al.get('lines'):
            rank = (float(ver.get('char_cov') or 0) * 90.0 + float(al.get('confirmed_ratio') or 0) * 45.0
                    + min(24.0, int(al.get('anchors') or 0) * 1.6) + float(ver.get('hit_count') or 0) * 0.8)
            if ver.get('ok'):
                rank += 25.0
            if cand.get('from_songid'):
                rank += 5.0
            if al.get('partial_asr_fit'):
                rank += 6.0
            if asr_strong:
                rank += full_content * 80.0
            evaluated.append((rank, cand, ver, al))
    # W16-L 同分选优统一规则：综合分相同 → 整曲内容重合度高者优先 → 字符核验覆盖高者优先 → 保底不乱的候选先入
    evaluated.sort(key=lambda x: (-round(float(x[0] or 0), 3), -float((x[2] or {}).get('full_content') or 0),
                                  -float((x[2] or {}).get('char_cov') or 0)))
    # 横向防错配：某同名候选与整曲 ASR 重合显著低于另一候选时，不因来源/标题/锚点分高而胜出
    if len(evaluated) > 1 and not allow_partial and asr_strong:
        try:
            _items = [{'rank': e[0], 'content': float((e[2] or {}).get('full_content') or 0)} for e in evaluated]
            _pick = pick_candidate_by_content(_items)
            if _pick > 0:
                _chosen = evaluated[_pick]
                evaluated = [_chosen] + [e for _i, e in enumerate(evaluated) if _i != _pick]
        except Exception:
            pass
    return evaluated


def _pure_asr_lines(asr_lines_clean):
    return [[round(float(x[0]), 2), str(x[1])] for x in (asr_lines_clean or [])]


def _generate_from_audio(item, asr_data, asr_clean_lines, vinfo, budget='balanced', manual_fast=False,
                         reason_prefix='', start_ts=0.0, follow_current=False, manual_task=False):
    """标题不可信或标题候选被音频否决后的统一音频主导生成流程。"""
    key = _item_key(item)
    dur = _lyr()._it_dur(item)
    b = budget if budget in BUDGETS else get_cfg()['budget']
    fast_mode = manual_fast or b == 'fast'
    vtype = vinfo.get('video_type') or 'regular_song'
    target_end = float(asr_data.get('covered_to') or asr_data.get('max_sec') or 0) or dur
    max_sec_field = float(asr_data.get('max_sec') or 0)
    align_dur = max(target_end, max_sec_field + 20.0) if asr_data.get('partial') else (dur or None)

    asr_clean_data = dict(asr_data)
    asr_clean_data['lines'] = asr_clean_lines
    probe_asr = _first_vocal_probe(asr_clean_data, asr_clean_lines, max_sec_field, dur)
    try:
        _asr_cov_ok, _asr_cov_reason = asr_vocal_coverage_ok(asr_clean_lines, dur)
    except Exception:
        _asr_cov_ok, _asr_cov_reason = True, ''

    candidates = []
    # 1) 先用识别文本去曲库正文反查（网络查询，不占 GPU；eco 预算跳过额外反查）
    if b != 'eco':
        _set_stage(key, '正在根据识别唱词反查原曲曲库…', 34.0)
        snip_cands = _search_lrc_by_snippets(
            asr_clean_lines[:24], max_snippets=(2 if fast_mode else 3), per_snip=5,
            timeout_budget=(8.0 if fast_mode else 12.0))
        candidates.extend(snip_cands)

    evaluated = _best_aligned_candidate(
        item, candidates, asr_clean_data, probe_asr, budget=b, manual_fast=manual_fast,
        max_eval=(2 if fast_mode else 3), allow_partial=(vtype == 'montage_gmv_cover'))
    # 识别文本过短（仅铃声/前奏）或首轮无结果：继续按标题补充搜索候选，不草率判定完成
    if not evaluated and not _asr_cov_ok and b != 'eco':
        try:
            _more_cands = _search_lrc_by_title(item, max_queries=3, max_songs=6, timeout_budget=8.0)
            if _more_cands:
                candidates.extend(_more_cands)
                evaluated = _best_aligned_candidate(
                    item, candidates, asr_clean_data, probe_asr, budget=b, manual_fast=manual_fast,
                    max_eval=(3 if fast_mode else 4), allow_partial=(vtype == 'montage_gmv_cover'))
        except Exception:
            pass

    # 2) 若反查没有很强结果且预算允许，再听歌识曲确认身份（识曲结果同样过 ASR 核验）
    need_songid = (b != 'eco' or manual_fast) and not (
        evaluated and evaluated[0][1].get('from_snippet') and float(evaluated[0][2].get('char_cov') or 0) >= 0.32
        and int(evaluated[0][3].get('anchors') or 0) >= 4)
    sid_rec = None
    if need_songid:
        _check_abort(key, start_ts, follow_current, manual_task)
        _set_stage(key, '正在用听歌识曲确认真实曲目身份…', 40.0)
        sid_rec, sid_cands = _songid_candidates(item, budget=b, manual_fast=manual_fast,
                                               timeout_s=(24.0 if fast_mode else 42.0))
        if sid_cands:
            cand_all = sid_cands + candidates
            evaluated = _best_aligned_candidate(
                item, cand_all, asr_clean_data, probe_asr, budget=b, manual_fast=manual_fast,
                max_eval=(3 if fast_mode else 4), allow_partial=(vtype == 'montage_gmv_cover'))

    # 3) 找到经音频核验的原词：C 类混合拼接，其余原词对轴 + 多段补齐
    if evaluated:
        best_rank, best_cand, best_ver, best_al = evaluated[0]
        if vtype == 'montage_gmv_cover':
            pool = []
            # 把多个评估通过的原词候选中真正与音频对齐的句子一起放入原词池
            for _rk, _cand, _ver, _al in evaluated[:3]:
                for ln in (_al.get('lines') or []):
                    pool.append(list(ln))
            mixed, minfo = mix_lrc_with_asr(pool, asr_clean_lines, item=item, threshold=0.55, return_info=True)
            note = '%s；已用 %s 的原词辅助（字符核验 %.0f%%）' % (minfo['match_note'], best_cand.get('match'), float(best_ver.get('char_cov') or 0) * 100)
            if reason_prefix:
                note = reason_prefix + '；' + note
            return _finalize_result(
                item, mixed, vinfo, note, source='smart_mix', source_name='智能拼接字幕（原词+AI听写）',
                match=str(best_cand.get('match') or best_cand.get('song_name') or _title_of(item)),
                align_info={'scale': best_al.get('scale', 1.0), 'shift': best_al.get('shift', 0.0), 'note': note},
                asr_lang=asr_data.get('lang') or '',
                extra_fields={'orig_lines_count': minfo['orig_count'], 'asr_lines_count': minfo['asr_count']},
                asr_lines=asr_clean_lines)

        base_lines = best_al['lines']
        # W24 尾句短语锚点救援：从 evaluated 中取 best_cand 原始未截断 LRC，补回因短叹词未锚定而漏掉的尾句（用真实 ASR 时间）
        try:
            _orig_lrc_t = None
            for _ev_it in (evaluated or []):
                if isinstance(_ev_it, (list, tuple)) and len(_ev_it) >= 2 and isinstance(_ev_it[1], dict):
                    if _ev_it[1] is best_cand or str(_ev_it[1].get('match') or '') == str(best_cand.get('match') or ''):
                        _orig_lrc_t = list(_ev_it[1].get('lines') or [])
                        if _ev_it[1] is best_cand:
                            break
            if _orig_lrc_t:
                base_lines = _rescue_tail_phrase_anchors(base_lines, _orig_lrc_t, asr_clean_lines, dur)
        except Exception:
            pass
        extra_note = ''
        extra_matches = []
        fill_info = None
        # 长可视化或多曲覆盖不足时自动补齐后半段/其它歌段
        span_end = float(base_lines[-1][0]) if base_lines else 0.0
        span_start = float(base_lines[0][0]) if base_lines else 0.0
        lrc_span = max(0.0, span_end - span_start)
        need_fill = bool(dur and dur > 400 and lrc_span < min(dur, max(target_end, span_end)) * 0.55)
        try:
            _sig_fill, _ = _need_cluster_fill(base_lines, asr_clean_lines, dur, target_end)
            if _sig_fill:
                need_fill = True
        except Exception:
            pass
        if asr_data.get('partial'):
            need_fill = need_fill and max_sec_field > 0
        if need_fill:
            _set_stage(key, '检测到后续还有更多唱段，正在补齐后半部分歌词…', 78.0)
            _asl_for_fill = [x for x in asr_clean_lines if not lyrmod._is_stock_asr_line(str(x[1]))]
            merged, fill_info = _fill_uncovered_clusters(
                item, base_lines, _asl_for_fill, asr_clean_data, budget=b, manual_fast=manual_fast,
                max_searches=(0 if b == 'eco' else (4 if fast_mode else 3)),
                base_match=str(best_cand.get('match') or best_cand.get('song_name') or ''))
            base_lines = merged
            if fill_info['clusters']:
                extra_note = '；另补齐 %d 段主歌外唱段（原词补 %d 句、本曲听写补 %d 句）' % (
                    fill_info['clusters'], fill_info['lrc_added'], fill_info['asr_added'])
            extra_matches = fill_info.get('extra_matches') or []

        match_txt = str(best_cand.get('match') or best_cand.get('song_name') or '')
        if sid_rec and sid_rec.get('matched'):
            st_s = str(sid_rec.get('title') or '').strip()
            sa_s = str(sid_rec.get('artist') or '').strip()
            real_name = ('%s - %s' % (st_s, sa_s)).strip(' -')
            if st_s and st_s not in match_txt:
                match_txt = (real_name + (' / ' + match_txt if match_txt else '')).strip(' /')
        if extra_matches:
            match_txt = (match_txt + ' / ' + ' / '.join(extra_matches[:3])).strip(' /')

        note = '音频内容确认原曲（反查/识曲核验字符重合 %.0f%%）：%s' % (float(best_ver.get('char_cov') or 0) * 100, best_al['note'])
        if reason_prefix:
            note = reason_prefix + '；' + note
        note += extra_note
        if asr_data.get('partial') and max_sec_field <= 0:
            note += '；本段已覆盖前 %.0f 秒，后续播放/生成可继续分段续跑' % float(asr_data.get('covered_to') or 0)
        src_code = best_cand.get('source') or 'netease'
        _extra_main = {'smart_covered_sec': float(asr_data.get('covered_to') or 0),
                       'partial_coverage': bool(asr_data.get('partial'))}
        try:
            if best_al.get('coverage_restored'):
                _extra_main['coverage_restored'] = int(best_al.get('coverage_restored') or 0)
        except Exception:
            pass
        return _finalize_result(
            item, base_lines, vinfo, note, source=src_code,
            source_name=str(best_cand.get('source_name') or '网易云音乐'), match=match_txt or _title_of(item),
            cand=best_cand, align_info=best_al, asr_lang=asr_data.get('lang') or '',
            extra_fields=_extra_main,
            asr_lines=asr_clean_lines)

    # 4) 原词确实找不到（或 eco 预算不查曲库）：直接采用本曲真实人声听写文字与逐字时间戳
    if vtype == 'montage_gmv_cover':
        mixed, minfo = mix_lrc_with_asr([], asr_clean_lines, item=item, threshold=0.55, return_info=True)
        note = minfo['match_note'] + '；未找到足够匹配的原词版本，全部以本曲真实人声听写插入（eco 预算跳过识曲）' if b == 'eco' else (
            minfo['match_note'] + '；反查与识曲未找到可靠原词，采用本曲 AI 听写保证歌词来自本视频音频')
        return _finalize_result(
            item, mixed, vinfo, note, source='smart_mix', source_name='智能拼接字幕（原词+AI听写）',
            match=_title_of(item), asr_lang=asr_data.get('lang') or '',
            align_info={'scale': 1.0, 'shift': 0.0, 'note': note},
            asr_lines=asr_clean_lines)

    lines = _pure_asr_lines(asr_clean_lines)
    lg = str(asr_data.get('lang') or '')
    note = ('已采用本视频真实人声听写生成字幕（%d 句，语言 %s）；未匹配到可靠原词或处于省资源预算，'
            '绝不套用标题猜测或旧缓存里的错歌歌词。' % (len(lines), lg or 'auto'))
    if reason_prefix:
        note = reason_prefix + '；' + note
    _extra_short = None
    if not _asr_cov_ok:
        # 短文本/仅前奏/铃声段不得判为完整字幕完成，标记待补齐供前台继续搜索/识别
        _extra_short = {'asr_short_incomplete': True, 'time_ok': False, 'smart_verified': False}
        note += '；%s，未判为全曲完成' % (_asr_cov_reason or '识别文本覆盖不足')
    return _finalize_result(
        item, lines, vinfo, note, source='asr_local', source_name='本机AI原声识别（音频实证）',
        match=_title_of(item), asr_lang=lg, align_info={'scale': 1.0, 'shift': 0.0, 'note': note},
        extra_fields=_extra_short, asr_lines=asr_clean_lines)


_EXPLICIT_MANUAL = {}


def _mark_explicit_manual(key):
    """登记用户手动「生成字幕」请求（30 分钟内有效），保证任何模式下不被后台暂停策略拦截或中止。"""
    if not key:
        return
    with _LOCK:
        now = time.time()
        for k in list(_EXPLICIT_MANUAL.keys()):
            if now - float(_EXPLICIT_MANUAL.get(k) or 0) > 1800.0:
                _EXPLICIT_MANUAL.pop(k, None)
        _EXPLICIT_MANUAL[str(key)] = now


def _is_explicit_manual(key):
    if not key:
        return False
    with _LOCK:
        ts = _EXPLICIT_MANUAL.get(key)
        if ts is None:
            return False
        if time.time() - float(ts) > 1800.0:
            _EXPLICIT_MANUAL.pop(key, None)
            return False
        return True


def _should_abort(key, start_ts, follow_current=False, manual_task=False, ignore_bg_pregen=False):
    # 显式取消/切歌作废优先于一切手动标记：cancel_tasks 之后启动的旧任务立即中止（含原 manual 任务）
    if key and float(_CANCEL_TS.get(key, 0.0) or 0.0) > float(start_ts or 0.0) + 1e-3:
        return True
    try:
        import lyric_task_manager as _ltm_ab
        if _ltm_ab.is_current_thread_cancelled(key):
            return True
    except Exception:
        pass
    if manual_task or _is_explicit_manual(key):
        return False
    # 非 ktv 模式下：后台自动字幕任务在任何检查点立即协作中止，释放 GPU
    try:
        import play_modes as _pm_ab
        if not ignore_bg_pregen and not _pm_ab.bg_subtitle_auto_enabled():
            return True
    except Exception:
        pass
    with _LOCK:
        # 用户显式点了「生成字幕」的手动任务在跑且不是自己：非手动任务立即让位
        for mk, minfo in list(_MANUAL_RUNNING.items()):
            if mk != key and float(minfo.get('started') or 0) >= float(start_ts or 0) - 0.5:
                return True
        # W15-B 前台优先：当前播放曲/跟随当前曲的歌词识别任务在本次后台任务之后启动时，后台在下一检查点立即让位
        if not follow_current:
            for mk, minfo in list(_FOREGROUND_RUNNING.items()):
                if mk != key and float(minfo.get('started') or 0) >= float(start_ts or 0) - 0.5:
                    return True
        # 跟随当前播放曲的自动任务，在切歌后立即让位给新歌
        cur_play = str(_CURRENT_PLAY.get('key') or '')
        cur_ts = float(_CURRENT_PLAY.get('ts') or 0)
        if follow_current and cur_play and cur_play != key and cur_ts >= float(start_ts or 0) - 1.0:
            return True
    return False


def _check_abort(key, start_ts, follow_current=False, manual_task=False):
    if _should_abort(key, start_ts, follow_current, manual_task):
        raise _Preempted('当前有更高优先级字幕任务，后台让位')


def _montage_time_groups(asr_lines, max_groups=6):
    """W18-L：把混剪/串烧的识别行按时间切成多组供片段反查原曲（纯函数）。

    - 先按 >22s 大间隔自然分组；
    - 串烧连续混音通常没有长静音，再把最大的组按行数/最大局部间隔递归二分，直到组数达上限或组过小；
    - 每组至少 3 行，避免把单句噪声当一组去搜。
    """
    rows = []
    for x in (asr_lines or []):
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        try:
            t = float(x[0])
        except Exception:
            continue
        if len(_norm_match(x[1])) >= 2:
            rows.append(list(x))
    if len(rows) < 4:
        return [rows] if rows else []
    rows.sort(key=lambda z: float(z[0]))
    nat, cur = [], []
    for x in rows:
        if cur and float(x[0]) - float(cur[-1][0]) > 22.0:
            nat.append(cur)
            cur = []
        cur.append(x)
    if cur:
        nat.append(cur)
    out = [g for g in nat if g]
    max_groups = max(1, int(max_groups))
    while len(out) < max_groups:
        cand_idx = None
        best_span = -1.0
        for i, g in enumerate(out):
            if len(g) < 6:
                continue
            span = float(g[-1][0]) - float(g[0][0])
            if span > best_span:
                best_span = span
                cand_idx = i
        if cand_idx is None:
            break
        g = out[cand_idx]
        mid = len(g) // 2
        lo, hi = max(2, mid - 3), min(len(g) - 2, mid + 3)
        best_j, best_sc = mid, -1e9
        for j in range(lo, hi + 1):
            gap = float(g[j][0]) - float(g[j - 1][0])
            sc = gap - abs(j - mid) * 0.35
            if sc > best_sc:
                best_sc, best_j = sc, j
        out[cand_idx:cand_idx + 1] = [g[:best_j], g[best_j:]]
    out.sort(key=lambda g: float(g[0][0]))
    return [g for g in out if len(g) >= 1]


def _generate_body(item, budget='balanced', force=False, manual_fast=False, max_sec=0, follow_current=False):
    key = _item_key(item)
    title = _title_of(item)
    dur = _lyr()._it_dur(item)
    start_ts = time.time()
    t0 = time.time()
    cfg = get_cfg()
    b = budget if budget in BUDGETS else cfg['budget']
    with _LOCK:
        manual_task = key in _MANUAL_RUNNING and manual_fast

    lyrmod = _lyr()
    cur0 = lyrmod._read_cache(key)
    vinfo = classify_video(item)
    vtype = vinfo['video_type']
    _job_progress(key, item, '分析视频类型与已有缓存', 2.0, vinfo=vinfo, done=False)
    with _LOCK:
        st = _STATUS.get(key)
        if st is not None:
            st['method_note'] = vinfo.get('reason') or ''
            st['video_type'] = vtype
            st['video_type_label'] = vinfo.get('video_type_label') or ''

    # 用户已固化(confirmed_by_user)的字幕为唯一权威值：任何自动/重新生成都不得覆盖
    if isinstance(cur0, dict) and cur0.get('lines') and cur0.get('confirmed_by_user'):
        out = dict(cur0, cached=True, smart_pending=False,
                   smart_note='用户已固化当前字幕为唯一权威值，自动任务不再覆盖')
        _set_stage(key, '已保留用户固化字幕', 100.0)
        return out
    # W17-L：已明确判定「未匹配到可靠原词（宁缺勿错）」终态保护：自动后台生成不再反复重配覆盖，仅 force（手动重新生成）重试
    if (not force) and isinstance(cur0, dict) and cur0.get('ok') and cur0.get('lines') == [] \
            and str(cur0.get('source') or '') == 'lyrics_unreliable':
        out = dict(cur0, cached=True, smart_pending=False,
                   smart_note=cur0.get('smart_note') or '此前已判定未匹配到可靠原词，保持提示不再反复重配')
        _set_stage(key, '已保留「未匹配到可靠原词」提示（不反复重配）', 100.0)
        return out
    # W48：W46 分类落地 —— 自动任务对非音乐视频 / 明确纯音乐直接跳过（不做标题曲库匹配/ASR/LLM），手动生成仍可强跑
    if (not manual_fast) and (not force):
        try:
            _cat48 = str(vinfo.get('category') or '')
            if _cat48 == 'non_music':
                _n48 = '分类判定为非音乐视频（%s），无需生成歌词；已跳过候选/ASR/LLM' % (vinfo.get('video_type_label') or '非音乐视频')
                _set_stage(key, '非音乐视频（无需歌词），跳过生成', 100.0)
                return _finalize_result(
                    item, [], vinfo, _n48, source='skipped_non_music', source_name='非音乐视频（无需歌词）',
                    match='非音乐视频（无需歌词）', asr_lang='',
                    extra_fields={'non_music': True, 'needs_lyric': False, 'pure_music': False,
                                  'notice': _n48, 'time_ok': False, 'align_note': _n48})
            if _cat48 == 'instrumental':
                _t48 = str(item.get('title') or '')
                _vocal48 = re.search(r'弹唱|翻唱|人声|演唱|合唱|清唱|唱', _t48)
                _strong48 = (str(item.get('tname') or '') == '演奏') or bool(re.search(
                    r'纯音乐|伴奏|纯伴奏|instrumental|8-?bit|红白机音源|钢琴独奏|钢琴曲|四手联弹|交响|轻音乐', _t48, re.I))
                if _strong48 and not _vocal48:
                    _n48 = '分类判定为纯音乐/演奏/伴奏（无唱词），不硬配词'
                    _set_stage(key, '纯音乐（无唱词）提示', 100.0)
                    return _finalize_result(
                        item, [], vinfo, _n48, source='instrumental', source_name='纯音乐（无唱词）',
                        match='纯音乐（无唱词）', asr_lang='',
                        extra_fields={'pure_music': True, 'instrumental': True, 'needs_lyric': False,
                                      'notice': _n48, 'time_ok': False, 'align_note': _n48})
        except Exception:
            pass
    # W15-A：鬼畜/电音/meme 强制走本机 ASR 原句（或明确不可靠）；强证据纯音乐直接提示不硬配词
    _is_meme_body = False
    _meme_kind_body = '鬼畜/电音/meme'
    try:
        _mi_body = lyrmod.detect_meme_video(item) or {}
        _is_meme_body = bool(_mi_body.get('is_meme'))
        _meme_kind_body = _mi_body.get('kind') or _meme_kind_body
    except Exception:
        _is_meme_body = False
    _manual_locked_body = bool(isinstance(cur0, dict) and (cur0.get('manual_aligned') or cur0.get('manual_q') or cur0.get('manual_search'))
                               and cur0.get('lines'))
    if not _manual_locked_body:
        try:
            _conf_b = lyrmod._songid_conflict_info(item, cur0 if isinstance(cur0, dict) else {'song_id_applied': True})
        except Exception:
            _conf_b = None
        if _conf_b:
            _conf_rb = lyrmod._instrumental_conflict_result(item, key)
            _set_stage(key, '识曲为纯音乐版本（不套用歌词）', 100.0)
            return _finalize_result(
                item, [], vinfo, _conf_rb.get('notice') or '', source='instrumental_conflict',
                source_name='识曲为纯音乐版本（与视频人声版本不一致）', match=_conf_rb.get('match') or title,
                extra_fields={'instrumental_conflict': True, 'song_info': _conf_rb.get('song_info') or {},
                              'notice': _conf_rb.get('notice') or '', 'time_ok': False, 'align_note': _conf_rb.get('align_note') or ''})
    if not _manual_locked_body and not _is_meme_body:
        try:
            _ev_i_b, _ev_s_b, _ev_w_b = lyrmod._instrumental_evidence(item, cur0 if isinstance(cur0, dict) else None)
        except Exception:
            _ev_i_b, _ev_s_b, _ev_w_b = False, '', ''
        _ev_tokens_b = set(x.strip() for x in (_ev_s_b or '').split(',') if x.strip())
        _strong_inst = bool(_ev_i_b and (_ev_tokens_b & {'title', 'asr_no_vocal', 'songid', 'credits_only', 'instrumental'}))
        if _strong_inst:
            _inst_note_b = _ev_w_b if 'asr_no_vocal' in (_ev_s_b or '') else ''
            try:
                _pm_b = lyrmod._pure_music_subtitle(item, dur, evidence=_ev_s_b, note=_inst_note_b)
            except Exception:
                _pm_b = {}
            _ex_b = {k: _pm_b.get(k) for k in ('notice', 'display_title', 'song_info', 'instrumental', 'is_instrumental', 'instrumental_evidence') if _pm_b.get(k) is not None}
            _ex_b['pure_music'] = True
            _note_b = '判定为纯音乐/无人声（证据：%s），不硬配词；已按识曲信息给出歌名/专辑/作者' % (_ev_s_b or 'title')
            _set_stage(key, '纯音乐（无唱词）提示', 100.0)
            return _finalize_result(item, [], vinfo, _note_b, source='instrumental',
                                    source_name='纯音乐（无唱词）', match='纯音乐（无唱词）',
                                    asr_lang='', extra_fields=_ex_b)

    # 已核验缓存或手动校对缓存直接秒回（force=True 由用户显式触发生成时除外手动校对保护）
    if not force and isinstance(cur0, dict) and cur0.get('lines'):
        if cur0.get('manual_aligned'):
            out = dict(cur0, cached=True, smart_pending=False, smart_note='用户手动校对字幕，直接保留')
            _set_stage(key, '已保留手动校对字幕', 100.0)
            return out
        # W17-L：除 smart_verified 外，已按本曲人声逐句/锚点打轴（linewise_aligned / cover_linear_fit / subset_extracted）
        # 且体检健康的缓存也直接复用，不再每次重复生成（旧版只有 smart_verified 走复用，修复过的缓存会被反复重算覆盖）
        _trust_kind = bool(cur0.get('smart_verified') or cur0.get('linewise_aligned')
                           or cur0.get('cover_linear_fit') or cur0.get('subset_extracted'))
        if _trust_kind and not _is_meme_body:
            # 缓存健康体检：低覆盖短版、现场版未重锚(沿用原版时间轴)或与本曲 ASR 内容明显不符的缓存即使带 smart_verified 也不直接复用
            _cur_bad = ''
            try:
                _cur_bad = cache_timeline_health(cur0, item, dur, vtype, title, bool(lyrmod._is_instrumental_like(item)))
            except Exception:
                _cur_bad = ''
            if not _cur_bad:
                try:
                    _cur_bad = cache_coverage_health(cur0, dur, vtype, title, bool(lyrmod._is_instrumental_like(item)))
                except Exception:
                    _cur_bad = ''
            if not _cur_bad:
                try:
                    _asr_cur = read_cached_asr(item, max_sec=0)
                    if _asr_cur and _asr_cur.get('lines'):
                        _cur_bad = cache_content_health(
                            cur0, _asr_cur.get('lines'), dur, title, vtype,
                            bool(lyrmod._is_instrumental_like(item)))
                except Exception:
                    pass
            if not _cur_bad:
                out = dict(cur0, cached=True, smart_pending=False)
                _set_stage(key, '已有经音频核验的智能字幕缓存', 100.0)
                return out

    # W13 多歌手/多歌曲混剪（Mashup / Remix / 梦幻联动）：标题解析出多首来源歌 → 抽取各歌原词 + 逐字人声锚点打轴
    # 只读本机已有 ASR 缓存 + 只读多源歌词检索（不新跑 GPU ASR、不下载音视频）；失败则回落原流程
    try:
        import mashup_lyric as _mm_g
        if _mm_g.is_mashup_candidate(item) and _mm_g.should_take_precedence(item):
            _set_stage(key, '多歌混剪：解析来源歌、抽取原词并用逐字人声锚点打轴…', 24.0)
            _job_progress(key, item, '多歌混剪：解析来源歌、抽取原词并逐句人声锚定…', 24.0, vinfo=vinfo, done=False)
            _mm_res = _mm_g.generate_for_item(item, asr=read_cached_asr(item, max_sec=0), force=bool(force))
            if isinstance(_mm_res, dict) and _mm_res.get('ok') and _mm_res.get('lines'):
                _mm_res['video_type'] = 'mashup'
                _mm_res['video_type_label'] = '多歌手/多歌曲混剪（原词抽取+逐句打轴）'
                with _LOCK:
                    _st_mm = _STATUS.get(key)
                    if _st_mm is not None:
                        _st_mm['video_type'] = 'mashup'
                        _st_mm['video_type_label'] = _mm_res['video_type_label']
                _set_stage(key, '多歌混剪原词抽取+打轴完成', 100.0)
                return _mm_res
    except Exception as _e_mm:
        _ml_log_safe('mashup lyric err: ' + repr(_e_mm)[:120], key)

    # 获取本地 ASR（优先缓存，几乎不额外耗 GPU）
    _check_abort(key, start_ts, follow_current, manual_task)
    asr_stage = '正在聆听音频并识别真实唱词…'
    _job_progress(key, item, asr_stage, 10.0, vinfo=vinfo, done=False)
    asr_data = run_asr_full(item, lang=None, max_sec=max_sec, budget=b, manual_fast=manual_fast, force=False,
                             should_abort=(lambda: _should_abort(key, start_ts, follow_current, manual_task)))
    _check_abort(key, start_ts, follow_current, manual_task)
    raw_asr_lines = (asr_data or {}).get('lines') or []
    asr_clean = _clean_asr_lines_local(raw_asr_lines, (asr_data or {}).get('lang') or '')

    # W15-A：鬼畜/电音/meme 视频——优先本机 ASR 原句并明确标注不可靠；ASR 不足则标记不可靠，不回退曲库原词
    if _is_meme_body and not _manual_locked_body:
        if len(asr_clean) >= 2:
            _m_lines = _pure_asr_lines(asr_clean)
            _m_lg = str((asr_data or {}).get('lang') or '')
            _m_note = '鬼畜/电音/meme 视频（%s）：曲库原词不适用，已使用本机 ASR 原句（可能含空耳/音效拟声）' % _meme_kind_body
            return _finalize_result(
                item, _m_lines, vinfo, _m_note, source='asr_local',
                source_name='本机 ASR 原句（鬼畜/meme）', match=title, asr_lang=_m_lg,
                align_info={'scale': 1.0, 'shift': 0.0, 'note': _m_note},
                extra_fields={'meme': True, 'meme_kind': _meme_kind_body, 'unreliable': True,
                              'notice': '鬼畜/电音/meme 视频：已使用本机 ASR 原句（可能含空耳），未套用曲库原词',
                              'meme_note': _m_note},
                asr_lines=asr_clean)
        _m_notice = '鬼畜/电音/meme 视频：未能取得本机 ASR 原句，曲库歌词不可靠，未套用无关原词'
        return _finalize_result(
            item, [], vinfo, _m_notice, source='meme_unreliable',
            source_name='鬼畜/meme（歌词不可靠）', match=title,
            asr_lang=str((asr_data or {}).get('lang') or ''),
            extra_fields={'meme': True, 'meme_kind': _meme_kind_body, 'unreliable': True,
                          'notice': _m_notice, 'meme_note': _m_notice, 'time_ok': False},
            asr_lines=asr_clean)

    # 纯音乐 / 短片段判定：结合人声活动持续度与歌词跨度，不能仅凭 ASR 无词或多语误判
    try:
        _title_inst_like = bool(lyrmod._is_instrumental_like(item))
        inst_verdict, inst_reason = instrumental_verdict(asr_clean, dur, _title_inst_like)
    except Exception:
        _title_inst_like = False
        inst_verdict, inst_reason = 'vocal', ''
    if inst_verdict == 'instrumental':
        note = '音频本地转写未检测到连续人声（%s），按纯音乐/伴奏处理，已阻止套用无关曲库歌词。' % (inst_reason or '')
        try:
            _pm_i = lyrmod._pure_music_subtitle(item, dur, evidence='asr_no_vocal', note=note)
        except Exception:
            _pm_i = {}
        _ex_i = {k: _pm_i.get(k) for k in ('notice', 'display_title', 'song_info', 'instrumental', 'is_instrumental', 'instrumental_evidence') if _pm_i.get(k) is not None}
        _ex_i['pure_music'] = True
        _ex_i['asr_no_vocal'] = True
        return _finalize_result(
            item, [], vinfo, note, source='instrumental',
            source_name='纯音乐（无唱词）', match='纯音乐（无唱词）',
            asr_lang=str((asr_data or {}).get('lang') or ''), asr_lines=asr_clean,
            extra_fields=_ex_i)

    # 音频识别不可用的降级处理
    if not asr_data or not asr_data.get('ok') or len(asr_clean) < 2:
        asr_err = str((asr_data or {}).get('error') or '未识别到清晰人声')[:120]
        if vtype == 'generic_title':
            # 标题不可信时严禁退回调用标题 LRC；最多尝试识曲指纹（它本身是音频内容证据）
            if b != 'eco':
                _set_stage(key, '本地转写暂不可用，尝试听歌识曲指纹确认原曲…', 45.0)
                rec, sid_cands = _songid_candidates(item, budget=b, manual_fast=manual_fast, timeout_s=30.0)
                if rec and rec.get('matched') and sid_cands:
                    # 无 ASR 文本可核验时，取识曲给出并带时间轴的原曲 LRC（歌名本身来自音频指纹而非标题）
                    cand = sid_cands[0]
                    note = ('本地语音转写暂不可用（%s），但 Shazam 音频指纹已确认曲目为「%s」；'
                            '采用该真实曲目原词时间轴（未经逐句人声微调）。' % (asr_err, (str(rec.get('title')) + ' - ' + str(rec.get('artist') or '')).strip(' -')))
                    lines = [[round(float(x[0]), 2), str(x[1])] for x in cand['lines']]
                    return _finalize_result(
                        item, lines, vinfo, note, source=cand.get('source') or 'netease',
                        source_name='听歌识曲确认 · ' + str(cand.get('source_name') or '曲库'),
                        match=cand.get('match'), cand=cand, asr_lang='')
            return {'ok': False, 'error': '音频识别暂不可用（%s）；已拒绝使用通用标题匹配到的未核验曲库歌词以防错配' % asr_err}

        # 标题可信但识别不可用：退回原曲库匹配并标记为未音频核验的降级结果，避免反复重试
        try:
            r = lyrmod.get_lyrics(item, src='auto', force=bool(force))
            if isinstance(r, dict) and r.get('ok') and r.get('lines'):
                r = dict(r)
                r['smart_fallback'] = True
                r['smart_note'] = '本地音频转写暂不可用（%s），暂用曲库匹配首版' % asr_err
                lyrmod._write_cache(key, dict(r, cached=False))
                return r
        except Exception:
            pass
        return {'ok': False, 'error': '本地音频识别不可用（%s），曲库也未找到可用歌词' % asr_err}

    # 若 running 非手动任务在执行期间已被更新的手动任务抢占，在重步骤前让位
    _check_abort(key, start_ts, follow_current, manual_task)

    if vtype == 'generic_title':
        return _generate_from_audio(
            item, asr_data, asr_clean, vinfo, budget=b, manual_fast=manual_fast,
            reason_prefix='检测到通用可视化标题，已忽略标题曲库匹配并改由音频内容主导',
            start_ts=start_ts, follow_current=follow_current, manual_task=manual_task)

    # W18-L：串烧/混剪/合集优先使用已缓存的平台原片字幕作为文本观测（比本机 Whisper 更准、断句更自然）
    _used_platform_sub = False
    if vtype == 'montage_gmv_cover' or bool(vinfo.get('multi_song')):
        _plat_sub = _read_platform_subtitle(item)
        if _plat_sub:
            try:
                _pl_clean = _clean_asr_lines_local(_plat_sub.get('lines') or [], _plat_sub.get('lang') or '')
            except Exception:
                _pl_clean = []
            _loc_n = len(asr_clean)
            _loc_c = sum(len(_norm_match(x[1])) for x in asr_clean)
            _plt_n = len(_pl_clean)
            _plt_c = sum(len(_norm_match(x[1])) for x in _pl_clean)
            _dur_v = float(dur or lyrmod._it_dur(item) or 0)
            _plt_span = (float(_pl_clean[-1][0]) - float(_pl_clean[0][0])) if _plt_n >= 2 else 0.0
            if (_plt_n >= 6 and _plt_n >= max(6, int(_loc_n * 0.75)) and _plt_c >= int(_loc_c * 0.85)
                    and (not _dur_v or _plt_span >= _dur_v * 0.55)):
                asr_clean = _pl_clean
                asr_data = dict(asr_data or {}, lines=[[float(x[0]), str(x[1]), float(x[2])] for x in _pl_clean],
                                chars=_synthesize_chars_from_lines(_pl_clean),
                                lang=str(_plat_sub.get('lang') or (asr_data or {}).get('lang') or ''),
                                platform_sub=True)
                _used_platform_sub = True

    if vtype == 'montage_gmv_cover':
        # C 类：候选原词池（标题曲库 + 片段正文反查各段原曲）+ 全曲 ASR 逐句混合拼接
        _set_stage(key, '混剪/翻唱策略：收集原词候选并逐句比对唱词…', 24.0)
        title_cands = _get_title_lrc_candidate(
            item, q='', budget=b, manual_fast=manual_fast, force=force, allow_slow=(not manual_fast and b == 'balanced'))
        _check_abort(key, start_ts, follow_current, manual_task)

        # 多时间簇反查：串烧多为连续混音（句间静音 <2s），只按 >22s 间隙分组会只剩 1 组；
        # 通用按时间/行数切分成多组并并发反查，覆盖连续串烧里的多首原曲。
        seg_cands = []
        if (b != 'eco' or manual_fast) and asr_clean:
            max_groups = 8 if (manual_fast or b == 'fast') else 6
            groups = _montage_time_groups(asr_clean, max_groups=max_groups)

            def _search_group(g):
                if not g:
                    return []
                try:
                    _cands = _search_lrc_by_snippets(g, max_snippets=2, per_snip=4,
                                                      timeout_budget=7.0, window_sec=None) or []
                except Exception:
                    return []
                _r = (float(g[0][0]), max(float(x[2]) if len(x) >= 3 and x[2] else float(x[0]) + 3.0 for x in g))
                _out = []
                for c in _cands:
                    if isinstance(c, dict):
                        c = dict(c)
                        c['cluster_range'] = _r
                        _out.append(c)
                return _out

            _res_lists = _pool_map(_search_group, groups, max_workers=min(4, max(1, len(groups))),
                                   timeout_budget=12.0) if len(groups) > 1 else [_search_group(g) for g in groups]
            # 同一首歌可能跨多个时间组被搜到：合并其时间窗口（取并集），否则长歌只能对齐到首次出现的小组窗口
            _seg_seen = {}
            for _lst in (_res_lists or []):
                for c in (_lst or []):
                    if not isinstance(c, dict):
                        continue
                    _sg = str(c.get('song_id') or tuple(x[1] for x in c.get('lines', [])[:6]))
                    if _sg in _seg_seen:
                        _old = _seg_seen[_sg]
                        _o = _old.get('cluster_range') or (0.0, 0.0)
                        _n = c.get('cluster_range') or _o
                        _old['cluster_range'] = (min(float(_o[0]), float(_n[0])), max(float(_o[1]), float(_n[1])))
                    else:
                        _seg_seen[_sg] = c
                        seg_cands.append(c)

        # 把所有候选池各自与真实人声对齐：只把「人声证实唱到的原词句」放入拼接池
        n_title = len(title_cands)
        all_cands = list(title_cands) + list(seg_cands)
        seen_sig = set()
        eval_lrcs = []
        for c in all_cands:
            sig = str(c.get('song_id') or tuple(x[1] for x in c.get('lines', [])[:6]))
            if sig in seen_sig:
                continue
            seen_sig.add(sig)
            eval_lrcs.append(c)

        cand_maps = []
        used_norm_sets = []
        for idx_c, c in enumerate(eval_lrcs[:16]):
            # 同一首歌的不同歌手/版本 LRC 正文集合高度重合，先按文本集合 Jaccard 去重，只留一个版本
            line_set = {_norm_match(x[1]) for x in c.get('lines', []) if len(_norm_match(x[1])) >= 3}
            dup_text = False
            for old_set in used_norm_sets:
                if line_set and old_set:
                    jac = len(line_set & old_set) / float(len(line_set | old_set))
                    if jac >= 0.42:
                        dup_text = True
                        break
            if dup_text:
                continue

            if idx_c < n_title:
                local_asr = _slice_asr(dict(asr_data, lines=asr_clean), 0.0, 62.0)
                al = align_lrc_to_audio(c['lines'], dict(asr_data, lines=asr_clean), item, dur or None,
                                        drop_unmatched=False, global_reorder=False, keep_interpolated=False)
                conf_lines = list(al.get('lines') or [])
                sub_ns = [(_norm_match(x[1]), float(x[0])) for x in asr_clean]
                cr_lo, cr_hi = 0.0, max([float(x[0]) for x in conf_lines] + [60.0]) + 5.0
            else:
                cr = c.get('cluster_range') or (0.0, dur or 300.0)
                cr_lo, cr_hi = float(cr[0]), float(cr[1])
                lo_c, hi_c = max(0.0, cr_lo - 8.0), cr_hi + 20.0
                sub_asr = _slice_asr(dict(asr_data, lines=asr_clean), max(0.0, lo_c - 25.0), hi_c + 20.0)
                local_asr = _slice_asr(dict(asr_data, lines=asr_clean), max(0.0, cr_lo - 5.0), min(hi_c, cr_hi + 14.0))
                al = align_lrc_to_audio(c['lines'], sub_asr, item, None,
                                        drop_unmatched=True, global_reorder=False, keep_interpolated=False)
                conf_lines = [ln for ln in (al.get('lines') or []) if cr_lo - 12.0 <= float(ln[0]) <= cr_hi + 22.0]
                sub_ns = [(_norm_match(x[1]), float(x[0])) for x in (local_asr.get('lines') or [])]

            ver = verify_candidate_with_audio(item, c['lines'], local_asr)
            good_pool = []
            for ln in conf_lines:
                lnn = _norm_match(ln[1])
                t_ln = float(ln[0])
                if any(abs(t_ln - a_t) < (7.0 if idx_c < n_title else 10.0) and _text_match(lnn, a_n)[0] >= 0.50
                       for a_n, a_t in sub_ns):
                    good_pool.append([round(t_ln, 2), ln[1]])

            keep_entry = bool(len(good_pool) >= 3 and (
                ver.get('ok') or (len(good_pool) >= 5 and int(ver.get('hit_count') or 0) >= 3)))
            if keep_entry:
                used_norm_sets.append(line_set)
                cand_maps.append({
                    'cand': c, 'good': good_pool, 'ver': ver, 'al': al,
                    'is_title': idx_c < n_title,
                    'rank': (1000.0 if ver.get('ok') else 0.0) + float(ver.get('char_cov') or 0) * 500.0 + len(good_pool) * 3.0,
                })

        # 按核验强度从高到低入池；时间段已被更优候选覆盖的版本/错歌不再混入同一时间轴
        cand_maps.sort(key=lambda e: -e['rank'])
        pool = []
        accepted_ts = []
        contribs = []
        pool_meta_scale, pool_meta_shift = 1.0, 0.0
        for ent in cand_maps:
            good = ent['good']
            ov_cnt = sum(1 for ln in good if any(abs(float(ln[0]) - at) <= 2.8 for at in accepted_ts))
            ov_frac = ov_cnt / float(max(1, len(good)))
            if pool and ov_frac > 0.38:
                continue
            new_lines = []
            for ln in sorted(good, key=lambda x: float(x[0])):
                t_ln = float(ln[0])
                if any(abs(t_ln - at) < 2.2 for at in accepted_ts):
                    continue
                if any(abs(t_ln - float(nl[0])) < 1.2 and _norm_match(nl[1]) == _norm_match(ln[1]) for nl in new_lines):
                    continue
                new_lines.append(ln)
            if len(new_lines) >= (2 if not pool else 3):
                pool.extend(new_lines)
                for nl in new_lines:
                    accepted_ts.append(float(nl[0]))
                mname = str(ent['cand'].get('match') or '').strip()
                sname = _norm_match(ent['cand'].get('song_name') or mname.split(' - ')[0])
                contribs.append({'name': mname, 'song_key': sname, 'count': len(new_lines),
                                 'is_title': ent['is_title']})
                if ent['is_title'] and pool_meta_scale == 1.0 and pool_meta_shift == 0.0:
                    pool_meta_scale = float(ent['al'].get('scale') or 1.0)
                    pool_meta_shift = float(ent['al'].get('shift') or 0.0)

        # 池内句子已通过逐句人声对轴核验，阈值放宽到 0.50：错字较多的 ASR 句也能换回干净原词（避免每句错字残留）
        mixed, minfo = mix_lrc_with_asr(pool, asr_clean, item=item, threshold=0.50, return_info=True)
        # match 只写实际向时间轴贡献了原词句的曲目（按贡献句数排序，同名多版本只显示一个）
        contribs.sort(key=lambda x: -x['count'])
        matched_names = []
        used_song_keys = []
        for ct in contribs:
            if ct['count'] < 3:
                continue
            sk = ct['song_key']
            if sk and any(sk in ok2 or ok2 in sk for ok2 in used_song_keys if ok2 and sk):
                continue
            if sk:
                used_song_keys.append(sk)
            if ct['name'] and ct['name'] not in matched_names:
                matched_names.append(ct['name'])
        match_out = ' / '.join(matched_names[:3]) if matched_names else _title_of(item)
        note = minfo['match_note'] + '；策略：%s，原词句取原曲干净文本并贴本曲起音时间，改词/新增句保留本曲 AI 听写' % vinfo.get('video_type_label')
        if _used_platform_sub:
            note += '；已优先采用平台原片字幕作为文本观测'
        if not matched_names:
            note += ('（标题/片段候选与本曲唱词重合不足，未强行套用候选曲库名）' if title_cands else '（未匹配到可靠原词，采用本曲人声听写）')
        align_note = '有效原词池 %d 句（经去重与音频证实），混合拼接后 %d 句' % (len(pool), len(mixed))
        return _finalize_result(
            item, mixed, vinfo, note, source='smart_mix', source_name='智能拼接字幕（原词+AI听写）',
            match=match_out, align_info={'scale': pool_meta_scale, 'shift': pool_meta_shift, 'note': align_note},
            asr_lang=asr_data.get('lang') or '',
            extra_fields={'orig_lines_count': minfo['orig_count'], 'asr_lines_count': minfo['asr_count']},
            asr_lines=asr_clean)

    # A / B 共用标题候选核验入口
    allow_slow = (not manual_fast and b == 'balanced')
    _set_stage(key, '正在匹配标题候选原词并做音频内容核验…', 22.0)
    title_cands = _get_title_lrc_candidate(
        item, q='', budget=b, manual_fast=manual_fast, force=force, allow_slow=allow_slow)
    _check_abort(key, start_ts, follow_current, manual_task)

    asr_clean_data = dict(asr_data, lines=asr_clean)
    max_sec_field = float(asr_data.get('max_sec') or 0)
    probe_asr = _first_vocal_probe(asr_clean_data, asr_clean, max_sec_field, dur)

    if vtype == 'edited_version':
        # B 类：剪辑/变速/加长首尾 —— 线性最小二乘变速偏移拟合 + 逐句独立吸附 + 剔除未唱句 + 重排支持
        # 现场/Live 版（含候选 match 带 Live/现场）改走严格重锚：不保留线性拟合兜底行，人声实证不足则淘汰候选转音频主导
        best = None
        _title_live_b = is_live_like(item)
        for cand in title_cands[:4]:
            ver = verify_candidate_with_audio(item, cand['lines'], probe_asr)
            cand_live = bool(_title_live_b or is_live_like(item, str(cand.get('match') or '') + ' ' + str(cand.get('title') or '')))
            if cand_live:
                al = align_lrc_to_audio(cand['lines'], asr_clean_data, item, dur or None,
                                        drop_unmatched=False, global_reorder=True, keep_interpolated=True, live=True)
                _ok_al = bool(al.get('ok') and al.get('live_reanchored') and not al.get('studio_reused')
                              and int(al.get('anchors') or 0) >= 3
                              and len(al.get('lines') or []) >= max(4, int(len(cand.get('lines') or []) * 0.35)))
            else:
                al = align_lrc_to_audio(cand['lines'], asr_clean_data, item, dur or None,
                                        drop_unmatched=True, global_reorder=True, keep_interpolated=False)
                _ok_al = bool(al.get('ok') and len(al.get('lines') or []) >= 3
                              and (ver.get('ok') or (int(al.get('anchors') or 0) >= 3 and int(ver.get('hit_count') or 0) >= 2)))
            sc = (int(al.get('anchors') or 0) * 3.0 + len(al.get('lines') or []) * 0.5
                  + (35.0 if ver.get('ok') else 0.0) + float(ver.get('char_cov') or 0) * 30.0)
            if _ok_al:
                if best is None or sc > best[0]:
                    best = (sc, cand, ver, al)
        if best is None and (b != 'eco' or manual_fast):
            # 标题候选完全不像本曲：改由音频反查/识曲提供原曲再按剪辑版对齐
            ev = _best_aligned_candidate(
                item, _search_lrc_by_snippets(asr_clean[:20], max_snippets=3, timeout_budget=10.0),
                asr_clean_data, probe_asr, budget=b, manual_fast=manual_fast, max_eval=3, allow_partial=True)
            if ev:
                best_c = ev[0][1]
                ver = ev[0][2]
                _bl = bool(_title_live_b or is_live_like(item, str(best_c.get('match') or '')))
                al = align_lrc_to_audio(best_c['lines'], asr_clean_data, item, dur or None,
                                        drop_unmatched=not _bl, global_reorder=True,
                                        keep_interpolated=True, live=_bl)
                if (not _bl) or (al.get('ok') and al.get('live_reanchored')):
                    best = (0.0, best_c, ver, al)
        if best is not None:
            _sc, cand, ver, al = best
            base_lines = al['lines']
            # 加长首尾人声补齐：剪辑版只保留原曲唱到的句后，把片头/片尾额外人声段用听写/反查贴回
            if asr_clean:
                merged, finfo = _fill_uncovered_clusters(
                    item, base_lines, asr_clean, asr_clean_data, budget=b, manual_fast=manual_fast,
                    max_searches=(0 if b == 'eco' else 2),
                    base_match=str(cand.get('match') or cand.get('song_name') or ''))
                base_lines = merged
            else:
                finfo = {'asr_added': 0, 'lrc_added': 0}
            scale_v, shift_v = al.get('scale', 1.0), al.get('shift', 0.0)
            speed_note = ''
            if abs(scale_v - 1.0) >= 0.03:
                speed_note = '；检测到音频相对原曲时间轴比例 %.3f（约 %.2fx 速度变化）' % (scale_v, (1.0 / scale_v if scale_v else 1.0))
            note = ('剪辑/变速版自适应对轴：拟合 t_音频 = %.3f×t_LRC %+0.2f% s，原词 %d 句中人声证实保留 %d 句、'
                    '未唱/剪掉句剔除 %d 句，另补片头片尾等非主 LRC 人声 %d 句'
                    % (scale_v, shift_v, '', len(cand['lines']), int(al.get('confirmed') or 0), int(al.get('dropped') or 0),
                       int(finfo.get('asr_added') or 0) + int(finfo.get('lrc_added') or 0))) + speed_note
            return _finalize_result(
                item, base_lines, vinfo, note, source=cand.get('source') or 'netease',
                source_name=str(cand.get('source_name') or '网易云音乐'), match=str(cand.get('match') or title),
                cand=cand, align_info=al, asr_lang=asr_data.get('lang') or '', asr_lines=asr_clean)
        # 找不到可用原词则走音频主导原词/听写
        return _generate_from_audio(
            item, asr_data, asr_clean, vinfo, budget=b, manual_fast=manual_fast,
            reason_prefix='剪辑/变速版标题候选未通过人声核验，改由音频重新识别', start_ts=start_ts,
            follow_current=follow_current, manual_task=manual_task)

    # A. regular_song：先核验标题候选，通过则精对轴；不通过自动转音频主导
    evaluated = _best_aligned_candidate(
        item, title_cands, asr_clean_data, probe_asr, budget=b, manual_fast=manual_fast, max_eval=3)
    if evaluated:
        _rk, cand, ver, al = evaluated[0]
        base_lines = al['lines']
        # 规整但很长（>400s）的可视化/合集若后半首没有覆盖，自动补齐后续歌曲
        extra_note = ''
        extra_matches = []
        target_end = float(asr_data.get('covered_to') or 0) or dur
        lrc_span = (float(base_lines[-1][0]) - float(base_lines[0][0])) if base_lines else 0.0
        _sig_fill, _fill_clusters = _need_cluster_fill(base_lines, asr_clean, dur, target_end)
        _need_fill = bool(_sig_fill) or bool(
            dur and dur > 400 and lrc_span < min(dur, max(target_end, float(base_lines[-1][0]) if base_lines else 0)) * 0.45)
        if _need_fill:
            _set_stage(key, '检测到未覆盖的连续唱段（漏句/多段），正在按原词与人声锚点补齐…', 76.0)
            base_lines, finfo = _fill_uncovered_clusters(
                item, base_lines, asr_clean, asr_clean_data, budget=b, manual_fast=manual_fast,
                max_searches=(0 if b == 'eco' else 4),
                base_match=str(cand.get('match') or cand.get('song_name') or ''))
            if finfo.get('clusters'):
                extra_note = '；检测到未覆盖唱段，补齐 %d 个段落（原词 %d 句 + 听写 %d 句）' % (
                    finfo['clusters'], finfo['lrc_added'], finfo['asr_added'])
            extra_matches = finfo.get('extra_matches') or []

        match_txt = str(cand.get('match') or title)
        if extra_matches:
            match_txt = (match_txt + ' / ' + ' / '.join(extra_matches[:2])).strip(' /')
        note = ('常规单曲：候选原词已通过音频内容核验（字符重合 %.0f%%，%d 句重合），%s'
                % (float(ver.get('char_cov') or 0) * 100, int(ver.get('hit_count') or 0), al['note'])) + extra_note
        if asr_data.get('partial') and not max_sec:
            note += '；当前已覆盖前 %.0f 秒' % float(asr_data.get('covered_to') or 0)
        return _finalize_result(
            item, base_lines, vinfo, note, source=cand.get('source') or 'netease',
            source_name=str(cand.get('source_name') or '网易云音乐'), match=match_txt,
            cand=cand, align_info=al, asr_lang=asr_data.get('lang') or '', asr_lines=asr_clean)

    # 标题候选被音频否决 -> 转音频主导（反查 / 识曲 / 听写），旧错缓存将被核验后的正确歌词覆盖
    return _generate_from_audio(
        item, asr_data, asr_clean, vinfo, budget=b, manual_fast=manual_fast,
        reason_prefix='标题/旧缓存候选未通过音频文本核验（判定疑似错配）',
        start_ts=start_ts, follow_current=follow_current, manual_task=manual_task)


# ---------------------------------------------------------------------------
# 10. 任务注册、优先级与对外入口
# ---------------------------------------------------------------------------
def _get_key_lock(key):
    with _LOCK:
        lk = _KEY_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _KEY_LOCKS[key] = lk
        return lk


def is_running(key):
    with _LOCK:
        return str(key or '') in _RUNNING


def running_keys():
    with _LOCK:
        return list(_RUNNING.keys())


def set_current_key(key):
    key = str(key or '').strip()
    if key:
        with _LOCK:
            _CURRENT_PLAY['key'] = key
            _CURRENT_PLAY['ts'] = time.time()


def request_manual_priority(key):
    """用户点击「生成字幕」：登记手动优先，唤醒预生成调度立即让路，手动结束后队列自动恢复。"""
    key = str(key or '').strip()
    if not key:
        return
    with _LOCK:
        _MANUAL_PRIORITY.update({'key': key, 'ts': time.time()})
        _FOREGROUND_PRIORITY.update({'key': key, 'ts': time.time(), 'reason': 'manual'})
    _wake_pregen_safe()
    try:
        _ml().log_event('lyric', '手动生成字幕优先', detail='用户触发优先生成 key=%s，后台预生成让位' % key, status='info')
    except Exception:
        pass


def request_foreground_priority(key, reason='current_play'):
    """W15-B 前台优先：登记当前播放曲的歌词/识别优先，唤醒预生成调度立即让路（纯内存，无副作用）。"""
    key = str(key or '').strip()
    if not key:
        return
    with _LOCK:
        _FOREGROUND_PRIORITY.update({'key': key, 'ts': time.time(), 'reason': str(reason or 'foreground')[:40]})
    _wake_pregen_safe()
    try:
        _ml().log_throttled(
            'lyric', '前台歌词任务优先',
            'w15b-fg|' + key,
            min_interval=6.0,
            detail='当前播放曲 key=%s 触发前台优先（%s），后台预生成队列立即让路；前台完成后自动恢复' % (key, str(reason or 'foreground')),
            status='info',
        )
    except Exception:
        pass


def manual_priority_pending(key=None):
    """预生成调度在启动新任务前调用：有正在执行的手动字幕任务且不是自己时返回 True。"""
    key = str(key or '')
    with _LOCK:
        if not _MANUAL_RUNNING:
            return False
        return any(mk != key for mk in _MANUAL_RUNNING.keys())


def foreground_priority_pending(key=None):
    """W15-B：当前播放曲/前台优先的歌词识别任务正在执行或刚登记时返回 True（供后台预生成/队列让路）。"""
    key = str(key or '')
    now = time.time()
    with _LOCK:
        for mk in _FOREGROUND_RUNNING.keys():
            if mk != key:
                return True
        fp = _FOREGROUND_PRIORITY
        fp_key = str(fp.get('key') or '')
        if fp_key and fp_key != key:
            try:
                age = now - float(fp.get('ts') or 0.0)
            except Exception:
                age = 999.0
            if age < 8.0:
                if fp_key in _RUNNING:
                    return True
                st = _STATUS.get(fp_key) or {}
                if not st and age < 3.0:
                    return True
    return False


def foreground_running_keys():
    """当前正在执行的前台优先任务 key 列表（只读）。"""
    with _LOCK:
        return list(_FOREGROUND_RUNNING.keys())


def should_yield_for_manual(cur_key, started_ts=0.0):
    """后台预生成单首执行中协作让位检查：存在手动/前台优先任务时尽快跳过后续重步骤。"""
    with _LOCK:
        for d in (_MANUAL_RUNNING, _FOREGROUND_RUNNING):
            for mk, minfo in d.items():
                if mk != cur_key and float(minfo.get('started') or 0) >= float(started_ts or 0) - 1.0:
                    return True
    return False


def _try_reserve(key, item, budget, manual_fast, follow_current, foreground=None):
    vinfo = classify_video(item)
    with _LOCK:
        if key in _RUNNING:
            return None
        tok = object()
        now = time.time()
        _is_man_r = bool(manual_fast or _is_explicit_manual(key))
        if foreground is None:
            _cur_play = str(_CURRENT_PLAY.get('key') or '')
            _is_fg_r = bool(_is_man_r or follow_current or (_cur_play and key == _cur_play))
        else:
            _is_fg_r = bool(foreground or _is_man_r)
        _RUNNING[key] = {'token': tok, 'manual': _is_man_r, 'foreground': _is_fg_r,
                         'started': now, 'title': _title_of(item)}
        if _is_man_r:
            _MANUAL_RUNNING[key] = {'token': tok, 'started': now}
        if _is_fg_r:
            _FOREGROUND_RUNNING[key] = {'token': tok, 'started': now, 'manual': bool(manual_fast),
                                        'reason': ('manual' if _is_man_r else ('follow_current' if follow_current else 'current_play'))}
        _STATUS[key] = {
            'key': key, 'name': _title_of(item)[:60], 'running': True, 'done': False,
            'cancelled': False, 'cancel_reason': '', 'preempted': False, 'preview_lines': [],
            'error': '', 'stage': '已接收任务，准备生成字幕', 'pct': 1.0,
            'video_type': vinfo.get('video_type') or 'regular_song',
            'video_type_label': vinfo.get('video_type_label') or '',
            'method_note': vinfo.get('reason') or '', 'lines_count': 0, 'result': None,
            'started': now, 'manual': bool(manual_fast), 'foreground': bool(_is_fg_r),
            'priority': ('foreground' if _is_fg_r else 'background'),
            'budget': budget or get_cfg()['budget'],
        }
        _FAIL_TS.pop(key, None)
        return tok


def _wake_pregen_safe():
    try:
        import sys as _sys
        pg = _sys.modules.get('pre_gen')
        ev = getattr(pg, '_WAKE', None) if pg is not None else None
        if ev is not None:
            ev.set()
    except Exception:
        pass


def asr_device_label():
    """当前本地识别的推理设备说明：NVIDIA/CUDA 可用返回 'cuda'，否则返回 'cpu'（CPU int8 降级，速度慢但功能完整）。"""
    try:
        return 'cuda' if bool(_lyr()._has_cuda_ok()) else 'cpu'
    except Exception:
        return 'cpu'


def _run_tracked(tok, item, budget, force, manual_fast, max_sec, follow_current):
    key = _item_key(item)
    t0 = time.time()
    with _LOCK:
        _r_info = dict(_RUNNING.get(key) or {})
    _is_fg_task = bool(_r_info.get('foreground'))
    _task_name = '智能字幕生成' + ('（手动）' if manual_fast else ('（前台优先）' if _is_fg_task else '（后台）'))
    try:
        _dev = asr_device_label()
        _gpu_real = (_dev == 'cuda')
        _ml().record_task_start('lyric', _task_name,
                                key=key, title=_title_of(item), gpu=_gpu_real,
                                detail='key=%s；推理设备=%s%s%s' % (key, 'GPU/CUDA' if _gpu_real else 'CPU降级（无N卡/CUDA）',
                                                             '' if _gpu_real else '；速度较慢但功能可完整降级运行',
                                                             '；优先级=前台优先（高于后台预生成）' if _is_fg_task else '；优先级=后台'))
    except Exception:
        pass
    res = None
    err = ''
    preempted = False
    lk = _get_key_lock(key)
    t_task_enter = time.time()
    try:
        import lyric_task_manager as _ltm_run
        _run_ctx = _ltm_run.begin(key, kind='smart_gen', meta={'manual': bool(manual_fast)}, register=False)
        _run_ctx.started = t_task_enter
        _run_ctx.gen = _ltm_run.get_gen(key)
        # 保持 started 与任务预留时间一致，_CANCEL_TS 在任务预留后写入才能判定作废
        _rinfo0 = None
        with _LOCK:
            _rinfo0 = dict(_RUNNING.get(key) or {})
        if _rinfo0.get('started'):
            _run_ctx.started = float(_rinfo0.get('started'))
    except Exception:
        _ltm_run = None
        _run_ctx = None
    try:
        with lk:
            if _run_ctx is not None and _ltm_run is not None:
                with _run_ctx.use():
                    res = _generate_body(item, budget=budget, force=force, manual_fast=manual_fast,
                                         max_sec=max_sec, follow_current=follow_current)
            else:
                res = _generate_body(item, budget=budget, force=force, manual_fast=manual_fast,
                                     max_sec=max_sec, follow_current=follow_current)
    except _Preempted as e:
        preempted = True
        res = {'ok': False, 'preempted': True, 'skipped': True, 'error': ''}
    except Exception as e:
        import traceback
        err = ('生成异常：%s' % str(e)[:140]).strip()
        try:
            _ml().log_event('lyric', '智能字幕引擎异常', detail='key=%s %s' % (key, traceback.format_exc()[-300:]), status='error')
        except Exception:
            pass
        res = {'ok': False, 'error': err}

    now = time.time()
    ctx_st_ts = float(_run_ctx.started if _run_ctx is not None else t_task_enter)
    was_cancelled = bool(
        (isinstance(res, dict) and res.get('cancelled'))
        or (_run_ctx is not None and _run_ctx.is_cancelled())
        or (preempted and float(_CANCEL_TS.get(key, 0.0) or 0.0) > ctx_st_ts - 0.05)
    )
    if was_cancelled:
        res = {'ok': False, 'cancelled': True, 'skipped': True, 'error': ''}
    with _LOCK:
        cur_r = _RUNNING.get(key)
        superseded = bool(cur_r is not None and cur_r.get('token') is not tok)
        st = _STATUS.get(key) or {}
        if not superseded:
            st['running'] = False
            st['done'] = True
            st['finished'] = now
        if superseded:
            pass
        elif was_cancelled:
            st.update({'error': '', 'cancelled': True, 'cancel_reason': str(getattr(_run_ctx, 'cancel_reason', '') or '')[:120],
                       'stage': '旧任务已让位' if str(getattr(_run_ctx, 'cancel_reason', '') or '') != 'manual_cancel' else '已停止',
                       'pct': 100.0, 'result': None, 'lines_count': 0})
        elif preempted:
            st.update({'error': '', 'preempted': True, 'stage': '已让位给当前优先任务（稍后自动续跑）', 'pct': 100.0, 'result': None, 'lines_count': 0})
        elif isinstance(res, dict) and res.get('ok') and not res.get('preempted'):
            if 'phonetics' not in res or len(res.get('phonetics') or []) != len(res.get('lines') or []):
                if res.get('lines'):
                    res.pop('phon_ver', None)
                    try:
                        _lyr()._attach_phonetics(res)
                    except Exception:
                        pass
            note_m = str(res.get('match_note') or res.get('smart_note') or res.get('method_note') or st.get('method_note') or '')
            st.update({'error': '', 'stage': '生成完成', 'pct': 100.0, 'result': res,
                       'lines_count': len(res.get('lines') or []), 'method_note': note_m})
            if res.get('video_type'):
                st['video_type'] = res.get('video_type')
                st['video_type_label'] = res.get('video_type_label') or st.get('video_type_label') or ''
        else:
            err_s = str((res or {}).get('error') if isinstance(res, dict) else '') or '未生成到可用字幕'
            st.update({'error': err_s, 'stage': '生成未完成：' + err_s[:48], 'result': None,
                       'lines_count': 0})
            _FAIL_TS[key] = now
        cur_r = _RUNNING.get(key)
        if cur_r is not None and cur_r.get('token') is tok:
            _RUNNING.pop(key, None)
        cur_m = _MANUAL_RUNNING.get(key)
        if cur_m is not None and cur_m.get('token') is tok:
            _MANUAL_RUNNING.pop(key, None)
        cur_f = _FOREGROUND_RUNNING.get(key)
        if cur_f is not None and cur_f.get('token') is tok:
            _FOREGROUND_RUNNING.pop(key, None)
            if str(_FOREGROUND_PRIORITY.get('key') or '') == key:
                _FOREGROUND_PRIORITY.update({'key': '', 'ts': 0.0, 'reason': ''})

    # 同步 lyrics._ALIGN_JOBS 终态与监控日志
    st_f = {}
    try:
        with _LOCK:
            st_f = dict(_STATUS.get(key) or {})
        if not superseded:
            _lyr()._job_set(key, name=_title_of(item), stage=st_f.get('stage') or '完成',
                            pct=100.0, done=True, error=st_f.get('error') or '')
    except Exception:
        pass

    dt_ms = (time.time() - t0) * 1000.0
    # 档案缓存：记录每个视频的自动/手动字幕生成判断结果（排队/让位/已取消等中间态不落盘）
    if not preempted and not was_cancelled and not superseded:
        try:
            import lyric_archive as _arc_rt
            _is_man_rt = bool(manual_fast or _is_explicit_manual(key) or force)
            _arc_rt.record_result(key, _arc_rt.OP_LYRIC_GEN, res if isinstance(res, dict) else {'ok': False},
                                  item=item, source=('manual' if _is_man_rt else 'auto'), manual=_is_man_rt)
        except Exception:
            pass
    try:
        fps = []
        cp = _lyr()._cache_path(key)
        if os.path.isfile(cp) and not preempted:
            fps.append(cp)
        _ml().log_event(
            'lyric', _task_name,
            detail='「%s」key=%s：%s；%s；行数=%d；耗时=%.1fs' % (
                _title_of(item)[:36], key, ('让位跳过' if preempted else (st_f.get('stage') or '')),
                str((res or {}).get('match') or '')[:50] if isinstance(res, dict) else '',
                len((res or {}).get('lines') or []) if isinstance(res, dict) else 0, dt_ms / 1000.0),
            duration_ms=dt_ms, files=fps, status=('info' if preempted else ('ok' if (res and res.get('ok')) else 'error')))
    except Exception:
        pass
    if manual_fast or not is_running(key):
        _wake_pregen_safe()
    try:
        if _ltm_run is not None and _run_ctx is not None:
            _ltm_run.finish_task(_run_ctx, error='')
    except Exception:
        pass
    return res


def generate_for_item(item, budget='balanced', force=False, manual_fast=False, max_sec=0,
                      follow_current=False, _external_tok=None):
    """智能字幕主入口（同步执行）。

    - 未被其它线程运行时：本线程立即占用该 key 执行并实时维护 smart_gen_status。
    - 已被其它线程生成同一 key 时：等待其完成并复用刚写入的缓存/结果，不并发重复识别。
    """
    if not item:
        return {'ok': False, 'error': '曲目不存在'}
    key = _item_key(item)
    if manual_fast or force:
        _mark_explicit_manual(key)
    b = budget if budget in BUDGETS else get_cfg()['budget']
    tok = _external_tok or _try_reserve(key, item, b, manual_fast, follow_current)
    if tok is not None:
        return _run_tracked(tok, item, b, force, manual_fast, float(max_sec or 0), follow_current)

    # 已有同 key 任务在跑：持有 key 锁等待其收尾，再读正式结果
    lk = _get_key_lock(key)
    lk.acquire()
    lk.release()
    with _LOCK:
        st = dict(_STATUS.get(key) or {})
    if st.get('result'):
        return dict(st['result'])
    cur = _lyr()._read_cache(key)
    if cur and cur.get('ok'):
        return dict(cur, cached=True, smart_pending=bool(st.get('running')))
    return {'ok': False, 'running': bool(st.get('running')), 'smart_pending': bool(st.get('running')),
            'error': st.get('error') or ''}


def start_background(item, budget=None, manual_fast=False, force=False, max_sec=0, follow_current=False,
                     foreground=None):
    """非阻塞启动智能生成；同 key 正在运行时返回 False（不重复启动）。

    W15-B 前台优先：当前播放曲/跟随当前曲（follow_current=True 或 key==当前播放 key）与手动任务标记为 foreground，
    跳过后台限流闸门（不会被后台预生成占用 GPU 卡住），并立即唤起预生成调度让路；后台队列随后自动恢复。
    """
    if not item:
        return False
    key = _item_key(item)
    if not key:
        return False
    with _LOCK:
        _cur_key_sb = str(_CURRENT_PLAY.get('key') or '')
    _is_man_sb = bool(manual_fast or _is_explicit_manual(key))
    if foreground is None:
        _is_fg_sb = bool(_is_man_sb or follow_current or (_cur_key_sb and key == _cur_key_sb))
    else:
        _is_fg_sb = bool(foreground or _is_man_sb)
    # 后台自动字幕 GPU 生成仅在 ktv 模式开启；手动点「生成字幕」（manual_fast 或显式手动登记）不受此限制
    if not manual_fast and not _is_explicit_manual(key):
        try:
            import play_modes as _pm_sb
            if not _pm_sb.bg_subtitle_auto_enabled():
                return False
        except Exception:
            return False
        # 档案去重：同一视频的自动字幕生成已跑过一次（成功或已判定失败）→ 不再重复跑后台自动任务；人工点击不受限
        try:
            import lyric_archive as _arc_sb
            if _arc_sb.should_skip_auto(key, _arc_sb.OP_LYRIC_GEN, item):
                return False
        except Exception:
            pass
        # 后台字幕限流闸门：GPU 忙/并发占用/用户正在操作电脑时排队暂缓，原因写入监控日志
        # W15-B：前台优先（当前播放曲/跟随当前曲）不走该闸门，直接抢占并让后台预生成让位
        if not _is_fg_sb:
            try:
                import moni_log as _ml_sb
                _g_sb = _ml_sb.bg_auto_gate(task='后台智能字幕', key=key)
                if not _g_sb.get('allow'):
                    return False
            except Exception:
                pass
    b = budget if budget in BUDGETS else get_cfg()['budget']
    if manual_fast or force or _is_explicit_manual(key):
        request_manual_priority(key)
    elif _is_fg_sb:
        request_foreground_priority(key, reason=('follow_current' if follow_current else 'current_play'))
    tok = _try_reserve(key, item, b, manual_fast, follow_current, foreground=_is_fg_sb)
    if tok is None:
        return False

    def _target():
        _run_tracked(tok, item, b, force, manual_fast, float(max_sec or 0), follow_current)

    try:
        t = threading.Thread(target=_target, daemon=True, name='smart-lyric-' + key[:14])
        t.start()
        return True
    except Exception as e:
        with _LOCK:
            _RUNNING.pop(key, None)
            _MANUAL_RUNNING.pop(key, None)
            _FOREGROUND_RUNNING.pop(key, None)
            _STATUS[key].update({'running': False, 'done': True, 'error': '后台线程启动失败：%s' % str(e)[:60]})
        return False


def cancel_tasks(keys=None, exclude_keys=None, reason='cancel'):
    """立即取消指定 key（keys=None 表示全部非 exclude_keys）的智能字幕任务。

    - 立即从 _MANUAL_RUNNING / _FOREGROUND_RUNNING 移除，停止其对其它新歌的跨曲优先级阻塞；
    - 记录 _CANCEL_TS（_should_abort 优先检查，手动任务也会立即让位）并清除 30 分钟显式手动标记；
    - 清理优先级占位并唤醒预生成调度。正在跑的子进程/GPU 任务在下一检查点/轮询中退出并释放锁。
    """
    now = time.time()
    ex = set(exclude_keys or ())
    kset = set(str(k) for k in (keys or []) if k)
    removed = {'manual': [], 'fg': [], 'running': []}
    with _LOCK:
        for mk in list(_MANUAL_RUNNING.keys()):
            if mk in ex:
                continue
            if keys is None or mk in kset:
                _MANUAL_RUNNING.pop(mk, None)
                removed['manual'].append(mk)
        for fk in list(_FOREGROUND_RUNNING.keys()):
            if fk in ex:
                continue
            if keys is None or fk in kset:
                _FOREGROUND_RUNNING.pop(fk, None)
                removed['fg'].append(fk)
        target_all = set(removed['manual']) | set(removed['fg']) | (kset if keys is not None else set(_RUNNING.keys()))
        target_all -= ex
        for tk in target_all:
            _CANCEL_TS[tk] = now
            try:
                _EXPLICIT_MANUAL.pop(tk, None)
            except Exception:
                pass
            rinfo = _RUNNING.get(tk)
            if rinfo is not None:
                # 从逻辑运行表移除，使新任务可立即重新登记（底层 _KEY_LOCKS 仍保证串行收尾，token 校验防旧线程误删新登记）
                _RUNNING.pop(tk, None)
                removed['running'].append(tk)
            st = _STATUS.get(tk)
            if st is not None and (keys is not None or st.get('running')):
                st.update({'running': False, 'done': True, 'cancelled': True, 'finished': now,
                           'error': '', 'cancel_reason': str(reason or 'cancel')[:120],
                           'stage': '旧任务已让位', 'result': None})
        if str(_MANUAL_PRIORITY.get('key') or '') in target_all:
            _MANUAL_PRIORITY.update({'key': '', 'ts': 0.0, 'token': None})
        if str(_FOREGROUND_PRIORITY.get('key') or '') in target_all:
            _FOREGROUND_PRIORITY.update({'key': '', 'ts': 0.0, 'reason': ''})
    _wake_pregen_safe()
    return {'ok': True, 'cancelled_keys': sorted(removed['running'] or (kset - ex)),
            'cleared_manual': removed['manual'], 'cleared_fg': removed['fg'], 'ts': now}


def start_smart_gen(item, fast=False, force=False):
    """供 POST /api/lyric/smart_gen 调用的原子启动接口（严格按路由契约返回字段）。"""
    if not item:
        key = ''
        return {'ok': False, 'key': key, 'started': False, 'already_running': False, 'error': '曲目不存在'}
    key = _item_key(item)
    # 切歌/手动强制生成：仅登记手动优先让其它后台任务在检查点自然让位，不批量取消预生成/识曲并写错误状态
    try:
        if force or fast:
            request_manual_priority(key)
    except Exception:
        pass
    with _LOCK:
        if key in _RUNNING and force:
            cancel_tasks(keys={key}, exclude_keys=None, reason='same_key_force_regen')
        if key in _RUNNING:
            return {'ok': True, 'key': key, 'started': False, 'already_running': True}
    # W17-L：一键生成前先读本地缓存：已有用户固化/手动校对，或（未显式 force 时）已按本曲人声核验且体检健康的缓存，
    # 直接返回已有结果，不重复跑 ASR/匹配/生成（减少重复调用与误覆盖）
    try:
        _cur_sg = _lyr()._read_cache(key)
        if isinstance(_cur_sg, dict) and _cur_sg.get('ok'):
            _trust_sg = bool(_cur_sg.get('confirmed_by_user') or _cur_sg.get('manual_aligned'))
            if not _trust_sg and not force and _cur_sg.get('lines'):
                if (_cur_sg.get('smart_verified') or _cur_sg.get('linewise_aligned')
                        or _cur_sg.get('cover_linear_fit') or _cur_sg.get('subset_extracted')):
                    try:
                        _dur_sg = _lyr()._it_dur(item)
                        _title_sg = str(item.get('title') or '')
                        _inst_sg = bool(_lyr()._is_instrumental_like(item))
                        _vi_sg = (classify_video(item) or {}).get('video_type') or 'regular_song'
                        _bad_sg = (cache_timeline_health(_cur_sg, item, _dur_sg, _vi_sg, _title_sg, _inst_sg)
                                   or cache_coverage_health(_cur_sg, _dur_sg, _vi_sg, _title_sg, _inst_sg))
                    except Exception:
                        _bad_sg = ''
                    _trust_sg = not _bad_sg
            if _trust_sg:
                _res_sg = dict(_cur_sg, cached=True, smart_pending=False)
                try:
                    with _LOCK:
                        _STATUS[key] = {'ok': True, 'key': key, 'running': False, 'done': True, 'error': '',
                                        'stage': '已复用本地可信字幕缓存', 'pct': 100.0, 'result': _res_sg,
                                        'lines_count': len(_res_sg.get('lines') or []), 'method_note': '',
                                        'video_type': '', 'video_type_label': '', 'foreground': False,
                                        'priority': 'manual'}
                except Exception:
                    pass
                return {'ok': True, 'key': key, 'started': False, 'already_running': False,
                        'cached': True, 'done': True, 'result': _res_sg}
    except Exception:
        pass
    _mark_explicit_manual(key)
    request_manual_priority(key)
    b = 'fast' if fast else get_cfg()['budget']
    ok_start = start_background(item, budget=b, manual_fast=bool(fast), force=bool(force), follow_current=False)
    if ok_start:
        return {'ok': True, 'key': key, 'started': True, 'already_running': False}
    with _LOCK:
        running_now = key in _RUNNING
    if running_now:
        return {'ok': True, 'key': key, 'started': False, 'already_running': True}
    return {'ok': False, 'key': key, 'started': False, 'already_running': False, 'error': '任务启动失败'}


def _preview_pairs(lines):
    out = []
    for x in (lines or [])[:500]:
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            try:
                out.append([round(float(x[0]), 2), str(x[1] or '')])
            except Exception:
                pass
    return out


def _is_internal_cancel_error(text):
    try:
        import lyric_task_manager as _tm_s
        return bool(_tm_s.is_internal_cancel_text(text))
    except Exception:
        s = str(text or '')
        return any(c in s for c in ('same_key_superseded', 'unified_smart_gen_force', 'smart_gen_new_priority'))


def get_smart_status(key):
    key = str(key or '')
    with _LOCK:
        st = dict(_STATUS.get(key) or {})
    vinfo = None
    if not st:
        return {
            'ok': True, 'key': key, 'running': False, 'done': False, 'cancelled': False, 'error': '',
            'stage': '准备就绪', 'pct': 0, 'video_type': '', 'video_type_label': '',
            'method_note': '', 'lines_count': 0, 'result': None, 'preview_lines': [], 'lines': [],
            'foreground': False, 'priority': 'none',
        }
    running = bool(st.get('running'))
    stage = str(st.get('stage') or '')
    pct = st.get('pct') if st.get('pct') is not None else 0
    # 运行中合并 lyrics._ALIGN_JOBS 的实时 ASR 子阶段文案与进度（单进程内读字典很快）
    if running:
        try:
            j = (_lyr()._ALIGN_JOBS.get(key) or {})
            if j and not j.get('done') and str(j.get('stage') or ''):
                stage = str(j.get('stage'))
                try:
                    pct = max(float(pct), min(92.0, float(j.get('pct') or 0) * 0.82))
                except Exception:
                    pass
        except Exception:
            pass
    cancelled = bool(st.get('cancelled'))
    err_s = str(st.get('error') or '')
    if err_s and _is_internal_cancel_error(err_s):
        cancelled = True if not running else False
        err_s = ''
    if cancelled and running:
        # 活跃运行态优先于历史 cancelled 残留标记（新任务复用 key 时绝不被旧标记误伤）
        cancelled = False
    if cancelled:
        err_s = ''
    res = st.get('result') if (st.get('done') and not err_s and not cancelled and isinstance(st.get('result'), dict)) else None
    if res is not None:
        if len(res.get('phonetics') or []) != len(res.get('lines') or []) and res.get('lines'):
            try:
                _lyr()._attach_phonetics(res)
            except Exception:
                pass
    top_lines = _preview_pairs((res or {}).get('lines') or st.get('lines') or [])
    pv = st.get('preview_lines') if isinstance(st.get('preview_lines'), list) and st.get('preview_lines') else (
        top_lines if top_lines else _preview_pairs((res or {}).get('lines') or []))
    lines_count = len((res or {}).get('lines') or []) if res is not None else int(st.get('lines_count') or 0)
    try:
        pct_out = round(float(pct), 1)
        if pct_out.is_integer():
            pct_out = int(pct_out)
    except Exception:
        pct_out = 0
    stage_out = stage
    if cancelled and (not stage_out or stage_out.startswith('生成未完成')):
        stage_out = '旧任务已让位'
    return {
        'ok': True,
        'key': key,
        'running': bool(running and not cancelled),
        'done': bool(st.get('done')) and not cancelled,
        'cancelled': bool(cancelled),
        'cancel_reason': str(st.get('cancel_reason') or '') if cancelled else '',
        'error': err_s,
        'stage': stage_out or ('准备就绪' if not running else ''),
        'pct': pct_out,
        'video_type': str(st.get('video_type') or ''),
        'video_type_label': str(st.get('video_type_label') or ''),
        'method_note': str(st.get('method_note') or ''),
        'lines_count': int(lines_count),
        'foreground': bool(st.get('foreground')),
        'priority': str(st.get('priority') or ('foreground' if st.get('foreground') else 'background')),
        'result': res,
        'lines': top_lines,
        'preview_lines': list(pv or [])[:500],
        'token': st.get('token'),
        'started': float(st.get('started') or 0.0),
        'finished': float(st.get('finished') or 0.0),
    }


# ---------------------------------------------------------------------------
# 11. 前台 /api/lyrics/<key> 默认智能包装（解决切歌默认错歌与坏缓存粘连）
# ---------------------------------------------------------------------------
def _get_light_lyrics_non_ktv(item, q='', force=False):
    """非 K歌字幕模式的纯轻量歌词获取：零 GPU、零后台 ASR 子进程、绝不返回 smart_pending=True。

    只读本地已有歌词缓存 + 网易云纯文本 LRC 搜索 + B站同视频平台字幕；找不到就简洁返回空歌词，不胡说错词。
    注意不调用 lyrics.get_lyrics(src='auto')（内部会跑 _quick_lang_probe GPU 和 _fast_local_asr 全曲 GPU），
    也不调用 src='netease'（内部 manual_audio_align 会跑 _anchor_asr_lines GPU 锚点识别）。
    """
    lyrmod = _lyr()
    key = _item_key(item)
    ver = lyrmod.LYRIC_CACHE_VER
    dur = 0
    try:
        dur = lyrmod._it_dur(item)
    except Exception:
        dur = 0
    vinfo = classify_video(item)
    vtype = vinfo.get('video_type') or 'regular_song'
    label = vinfo.get('video_type_label') or ''

    def _base_res():
        return {
            'ok': True, 'key': key, 'lyric_ver': ver, 'video_type': vtype, 'video_type_label': label,
            'smart_pending': False, 'smart_light': True, 'cached': False,
        }

    def _record_light(decision, res_obj):
        try:
            import lyric_archive as _arc_lg
            rr = dict(res_obj or {})
            rr['decision'] = str(decision)
            rr['ok'] = bool(rr.get('ok', True))
            rr['cache_ts'] = float(rr.get('ts') or 0)
            _arc_lg.record_result(key, _arc_lg.OP_LYRIC_DISPLAY, rr, item=item, source='auto', manual=False)
        except Exception:
            pass

    # 1) 本地已有歌词缓存：先做覆盖 + 内容健康体检；疑似短版/同名错配缓存不再当定稿展示
    try:
        cur = lyrmod._read_cache(key)
    except Exception:
        cur = None
    _cache_rejected = ''
    _asr_light = []
    try:
        _asr_l = read_cached_asr(item, max_sec=0)
        if _asr_l and _asr_l.get('lines'):
            _asr_light = _asr_l.get('lines')
    except Exception:
        _asr_light = []
    try:
        _inst_light = bool(lyrmod._is_instrumental_like(item))
    except Exception:
        _inst_light = False
    # W15-A：纯音乐/无人声提示 + 鬼畜/meme 自动取词（优先本机 ASR 原句或明确不可靠），人工固化/手动校对缓存优先
    _manual_protected = bool(isinstance(cur, dict) and (cur.get('confirmed_by_user') or cur.get('manual_aligned')) and cur.get('lines'))
    try:
        _meme_info = lyrmod.detect_meme_video(item)
    except Exception:
        _meme_info = {'is_meme': False}
    _is_meme = bool(_meme_info.get('is_meme'))
    # W15-A：识曲为纯音乐/伴奏版但视频是人声翻唱版本 → 缓存/新请求均不套用不相干歌词
    if isinstance(cur, dict) and cur.get('ok') and (cur.get('instrumental_conflict') or cur.get('source') == 'instrumental_conflict'):
        res = dict(cur)
        res.update(_base_res())
        res.update({'cached': True, 'instrumental_conflict': True, 'lines': [], 'phonetics': [],
                    'notice': cur.get('notice') or '识曲匹配到纯音乐/伴奏版本，与视频人声版本不一致；未套用曲库歌词',
                    'song_info': cur.get('song_info') or lyrmod._song_info_public(item),
                    'smart_note': '识曲版本为纯音乐/伴奏，原版人声歌词不适用于本视频；不硬配词'})
        return res
    # W17-L：已明确判定「未匹配到可靠原词（宁缺勿错）」是终态保护：自动/播放路径不再反复联网重配覆盖
    # （如【星尘infinity】血液型被错配《繁星，黯夜》/弱相关合成器版），只有用户显式 force（重新匹配/生成）才重试
    if (not force) and isinstance(cur, dict) and cur.get('ok') and cur.get('lines') == [] \
            and str(cur.get('source') or '') == 'lyrics_unreliable':
        res = dict(cur)
        res.update(_base_res())
        res.update({'cached': True, 'lines': [], 'phonetics': [], 'unreliable': True,
                    'notice': cur.get('notice') or '未匹配到可靠原词（宁缺勿错）',
                    'smart_note': cur.get('smart_note') or '此前已判定未匹配到可靠原词，保持提示不再反复重配'})
        return res
    if not _manual_protected and not _is_meme:
        try:
            _conf_lt = lyrmod._songid_conflict_info(item, cur if isinstance(cur, dict) else {'song_id_applied': True})
        except Exception:
            _conf_lt = None
        if _conf_lt:
            res = lyrmod._instrumental_conflict_result(item, key)
            res.update(_base_res())
            res['cached'] = False
            res['smart_light'] = True
            res['smart_note'] = res.get('notice')
            _record_light('light_none', res)
            return res
    if not _manual_protected and _is_meme:
        if isinstance(cur, dict) and cur.get('ok') and cur.get('lines') and str(cur.get('source') or '') in (
                'asr_local', 'asr', 'bcut', 'bilibili', 'smart_mix'):
            res = dict(cur)
            res.update(_base_res())
            res.update({'cached': True, 'meme': True, 'meme_kind': _meme_info.get('kind') or '鬼畜/电音/meme',
                        'unreliable': True, 'notice': cur.get('notice') or '鬼畜/电音/meme 视频：已使用本曲音频来源字幕（可能含空耳）',
                        'smart_note': '鬼畜/电音/meme 视频：不套曲库原词，使用本曲音频来源字幕（可能含空耳）'})
            _record_light('light_meme', dict(res, light_lines=res.get('lines') or []))
            return res
        res = lyrmod._meme_auto_result(item, None)
        res.update(_base_res())
        res['cached'] = False
        res['smart_light'] = True
        res['smart_note'] = res.get('notice') or '鬼畜/电音/meme 视频：曲库歌词不可靠，未套用无关原词'
        if res.get('lines'):
            try:
                lyrmod._attach_phonetics(res)
            except Exception:
                res['phonetics'] = []
        _record_light('light_meme' if res.get('lines') else 'light_none', dict(res, light_lines=res.get('lines') or []))
        return res
    if not _manual_protected:
        try:
            _ev_inst, _ev_str, _ev_why = lyrmod._instrumental_evidence(item, cur if isinstance(cur, dict) else None)
        except Exception:
            _ev_inst, _ev_str, _ev_why = False, '', ''
        if _ev_inst:
            _ev_note = _ev_why if 'asr_no_vocal' in (_ev_str or '') else ''
            res = lyrmod._pure_music_subtitle(item, dur, evidence=_ev_str, note=_ev_note)
            res.update(_base_res())
            res.update({'cached': False, 'smart_light': True,
                        'smart_note': '纯音乐（无唱词）：不硬配歌词' + (('；' + ('%s - %s' % (res.get('song_info', {}).get('title'), res.get('song_info', {}).get('artist') or '')).strip(' -')) if res.get('song_info') else '')})
            _record_light('light_pure', res)
            return res
    if cur and isinstance(cur, dict) and cur.get('ok') and cur.get('lines'):
        src_c = str(cur.get('source') or '')
        trusted_src = src_c in ('smart_mix', 'asr_local', 'asr', 'bilibili', 'bcut', 'compilation',
                                'manual', 'manual_edit', 'manual_aligned', 'bilibili_orig')
        _manual_q_cache = bool(cur.get('manual_q') or cur.get('manual_search'))
        skip_cached = (vtype == 'generic_title' and not (cur.get('smart_verified') or cur.get('verified_audio')
                                                         or cur.get('manual_aligned') or trusted_src or _manual_q_cache))
        if not skip_cached:
            _cache_bad = ''
            try:
                _cache_bad = cache_coverage_health(cur, dur, vtype, _title_of(item), _inst_light)
            except Exception:
                _cache_bad = ''
            if not _cache_bad and _asr_light and not _manual_q_cache:
                try:
                    _cache_bad = cache_content_health(cur, _asr_light, dur, _title_of(item), vtype, _inst_light)
                except Exception:
                    _cache_bad = ''
            if _cache_bad:
                _cache_rejected = _cache_bad
            else:
                res = dict(cur)
                res.update(_base_res())
                _live_light = ''
                try:
                    _live_light = cache_timeline_health(cur, item, dur, vtype, _title_of(item), _inst_light)
                except Exception:
                    _live_light = ''
                res.update({
                    'cached': True,
                    'lyric_ver': cur.get('lyric_ver') or ver,
                    'source': src_c or 'cache',
                    'source_name': str(cur.get('source_name') or '本地歌词缓存'),
                    'time_ok': cur.get('time_ok', True),
                    'has_time': cur.get('has_time', True),
                    'smart_note': '已复用本地歌词缓存（当前非 K歌模式，后台 GPU 字幕精修已暂停）',
                })
                if _live_light:
                    res['timeline_suspect'] = True
                    res['cache_health_note'] = _live_light
                    res['smart_note'] = '当前为现场/改编版且缓存未按本曲人声重锚，可在 K歌字幕模式或点「生成字幕」重新按本曲人声重锚'
                if len(res.get('phonetics') or []) != len(res.get('lines') or []):
                    try:
                        lyrmod._attach_phonetics(res)
                    except Exception:
                        res['phonetics'] = []
                _record_light('light_cached', res)
                return res

    # 1.5) 档案命中（零开销）：本视频上次轻量判断结果直接复用，不重复网络搜索/内容核验
    # W15-A：缓存被体检拒绝/不可用时也允许命中档案，避免每次播放都重新联网搜索同名候选
    if not force:
        try:
            import lyric_archive as _arc_lh
            _ent_lh = _arc_lh.get_entry(key, _arc_lh.OP_LYRIC_DISPLAY, item)
            _res_lh = (_ent_lh or {}).get('result') or {}
            _dec_lh = str(_res_lh.get('decision') or '')
            _cur_has_lines = bool(isinstance(cur, dict) and cur.get('ok') and cur.get('lines'))
            if (_dec_lh in ('light_ok', 'light_none', 'light_pure', 'light_meme') or _res_lh.get('instrumental') or _res_lh.get('meme')) and (
                    not _cur_has_lines or _dec_lh in ('light_pure', 'light_meme', 'light_none') or _res_lh.get('instrumental') or _res_lh.get('meme')):
                res = _base_res()
                if _dec_lh == 'light_pure' or _res_lh.get('instrumental'):
                    res.update({
                        'cached': True, 'archive_hit': True,
                        'source': 'instrumental', 'source_name': '纯音乐（无唱词）',
                        'match': str(_res_lh.get('match') or '纯音乐（无唱词）'), 'title': '纯音乐',
                        'display_title': '纯音乐', 'notice': str(_res_lh.get('notice') or '纯音乐（无唱词）'),
                        'instrumental': True, 'is_instrumental': True,
                        'instrumental_evidence': _res_lh.get('instrumental_evidence') or 'archive',
                        'song_info': _res_lh.get('song_info') or lyrmod._song_info_public(item),
                        'has_time': True, 'time_ok': True, 'lines': [], 'phonetics': [],
                        'smart_note': '已复用本地档案：纯音乐（无唱词），不硬配歌词（零开销）',
                    })
                    return res
                if _dec_lh == 'light_meme' or _res_lh.get('meme'):
                    _mlines = [list(x) for x in (_res_lh.get('light_lines') or [])]
                    res.update({
                        'cached': True, 'archive_hit': True,
                        'source': str(_res_lh.get('source') or ('asr_local' if _mlines else 'meme_unreliable')),
                        'source_name': str(_res_lh.get('source_name') or ('鬼畜/meme ASR 原句' if _mlines else '鬼畜/meme（歌词不可靠）')),
                        'match': str(_res_lh.get('match') or _title_of(item)),
                        'has_time': True, 'time_ok': bool(_mlines), 'lines': _mlines,
                        'meme': True, 'meme_kind': _res_lh.get('meme_kind') or '鬼畜/电音/meme', 'unreliable': True,
                        'notice': _res_lh.get('notice') or '鬼畜/电音/meme 视频：曲库歌词不可靠，未套用无关原词',
                        'smart_note': '已复用本地档案：鬼畜/meme 使用 ASR 原句/不可靠标注（零开销）',
                    })
                    res['phonetics'] = []
                    if res['lines']:
                        try:
                            lyrmod._attach_phonetics(res)
                        except Exception:
                            res['phonetics'] = []
                    return res
                res.update({
                    'cached': True, 'archive_hit': True,
                    'source': str(_res_lh.get('source') or ('netease' if _dec_lh == 'light_ok' else 'light_none')),
                    'source_name': str(_res_lh.get('source_name') or ('轻量曲库匹配（档案复用）' if _dec_lh == 'light_ok' else '轻量歌词匹配（档案复用）')),
                    'match': str(_res_lh.get('match') or _title_of(item)),
                    'has_time': True, 'time_ok': bool(_res_lh.get('time_ok', True)),
                    'lines': ([list(x) for x in (_res_lh.get('light_lines') or [])] if _dec_lh == 'light_ok' else []),
                    'smart_note': '已复用本地档案中的轻量歌词判断结果（零开销，不重复网络搜索/识别）',
                })
                res['phonetics'] = []
                if res['lines']:
                    try:
                        lyrmod._attach_phonetics(res)
                    except Exception:
                        res['phonetics'] = []
                return res
        except Exception:
            pass

    # 2) 轻量网易云曲库文本搜索（纯 HTTP 搜索与 LRC 文本下载，零 GPU、零音频对齐；不写正式缓存避免污染 K歌实证缓存）
    try:
        cands = _search_lrc_by_title(item, q=q, max_queries=2, max_songs=4, timeout_budget=6.0)
    except Exception:
        cands = []
    light_pool = []
    _credits_seen_light = False
    for c in (cands or []):
        if not isinstance(c, dict) or not c.get('ok'):
            continue
        lines = c.get('lines') or []
        try:
            _co_l, _eff_l = lyrmod._credit_only_lines(lines)
        except Exception:
            _co_l = False
        if _co_l:
            _credits_seen_light = True
            continue
        try:
            ok_v, _why_v = lyrmod._validate_lines(lines, dur, True, min_ratio=lyrmod.regular_cover_min_ratio(item, dur))
        except Exception:
            ok_v = len(lines) >= 4
        sc = float(c.get('score') or 0)
        name_ns = c.get('name_ns')
        if name_ns is not None:
            try:
                if float(name_ns) < 22 and sc < 60:
                    continue
            except Exception:
                pass
        if not ok_v or sc < 38:
            continue
        _ov = 1.0
        if _asr_light:
            try:
                _ov = content_overlap_score(lines, _asr_light)
            except Exception:
                _ov = 1.0
            # 与本机 ASR 文本明显不符的同名候选直接淘汰，按内容重合度择优
            if _ov < 0.28:
                continue
        light_pool.append((sc + (_ov * 120.0 if _asr_light else 0.0), c, lines, _ov))
    if light_pool:
        if _asr_light:
            light_pool.sort(key=lambda x: -x[0])
        _lsc, c, lines, _ov = light_pool[0]
        res = _base_res()
        res.update({
            'ok': True, 'source': c.get('source') or 'netease', 'source_name': '轻量曲库匹配 · 网易云',
            'match': c.get('match') or _title_of(item),
            'has_time': True, 'time_ok': True, 'lines': lines,
            'smart_note': '非 K歌模式轻量曲库匹配（未做后台 GPU 纠错与强制对齐；K歌请切到 K歌字幕模式或点「生成字幕」）',
        })
        if _asr_light:
            res['asr_match'] = round(_ov, 3)
        if _cache_rejected:
            res['cache_health_note'] = _cache_rejected
        try:
            lyrmod._attach_phonetics(res)
        except Exception:
            res['phonetics'] = []
        _record_light('light_ok', dict(res, light_lines=lines))
        return res

    if _credits_seen_light:
        res = lyrmod._pure_music_subtitle(item, dur, evidence='credits_only',
                                          note='曲库仅提供制作名单/版权声明，未检出真实唱词，按无人声/纯音乐处理')
        res.update(_base_res())
        res['cached'] = False
        res['smart_note'] = '纯音乐/无人声（曲库仅制作名单），不硬配歌词'
        _record_light('light_pure', res)
        return res

    # 3) B站同视频平台字幕（CC / 平台已上传的原声轨）：与当前 BV 直接绑定，不会串到别的歌，纯网络拉取零 GPU
    try:
        bsub = lyrmod._prov_bilibili(item, lyrmod._queries_for(item, q))
    except Exception:
        bsub = None
    if bsub and bsub.get('ok') and bsub.get('lines'):
        res = _base_res()
        loose = bool(bsub.get('loose_sub'))
        res.update({
            'ok': True, 'source': 'bilibili', 'source_name': 'B站平台字幕（轻量直取）',
            'match': bsub.get('match') or _title_of(item),
            'has_time': True, 'time_ok': not loose, 'loose_sub': loose,
            'lines': bsub.get('lines'), 'is_platform_sub': True,
            'smart_note': '非 K歌模式仅取平台自带字幕（后台 GPU 字幕识别已暂停）',
        })
        try:
            lyrmod._attach_phonetics(res)
        except Exception:
            res['phonetics'] = []
        _record_light('light_ok', dict(res, light_lines=res.get('lines') or []))
        return res

    # 4) 没有可靠歌词时宁可简洁不显示，也不启动后台 GPU 识别或显示未经验证的错词
    res = _base_res()
    res.update({
        'ok': True, 'source': 'light_none', 'source_name': '轻量歌词匹配',
        'match': _title_of(item), 'has_time': True, 'time_ok': False,
        'lines': [], 'phonetics': [],
        'smart_note': '非 K歌模式已暂停后台高负载字幕生成，暂无可信平台/曲库歌词（点「生成字幕」可手动立即生成）',
    })
    if _cache_rejected:
        res['cache_health_note'] = _cache_rejected
        res['timeline_suspect'] = True
        res['content_suspect'] = True
    _record_light('light_none', res)
    return res


def get_smart_lyrics(item, q='', force=False):
    """前台智能歌词入口：ktv 模式高质量智能核验与后台提前备好字幕；其余模式仅轻量曲库匹配不烧 GPU。"""
    if not item:
        return {'ok': False, 'error': '曲目不存在'}
    lyrmod = _lyr()
    key = _item_key(item)
    ver = lyrmod.LYRIC_CACHE_VER
    cfg = get_cfg()
    set_current_key(key)
    vinfo = classify_video(item)
    vtype = vinfo['video_type']
    label = vinfo['video_type_label']
    # 缓存健康体检用：当前曲目时长与纯音乐判定（只读，不触发网络/GPU）
    try:
        _dur_h = float(lyrmod._it_dur(item) or 0)
    except Exception:
        _dur_h = 0.0
    try:
        _inst_h = bool(lyrmod._is_instrumental_like(item))
    except Exception:
        _inst_h = False

    # 按需字幕性能预算：仅 ktv（K歌字幕火力全开）才做自动 GPU ASR 纠错/后台智能生成；
    # normal / wallpaper / karaoke_hardsub 直接走轻量曲库匹配并保证 smart_pending=False。
    try:
        import play_modes as _pm_lyr
        _bg_auto_lyr = _pm_lyr.bg_subtitle_auto_enabled()
    except Exception:
        _bg_auto_lyr = False
    if not _bg_auto_lyr:
        # W13 多歌混剪：非 K歌模式也允许命中已生成的混剪缓存 / 按只读原词检索生成（不跑 GPU ASR）
        try:
            import mashup_lyric as _mm_lt
            if _mm_lt.is_mashup_candidate(item) and _mm_lt.should_take_precedence(item):
                _mm_rc = _mm_lt.lyrics_response(item, key, force=bool(force))
                if isinstance(_mm_rc, dict) and _mm_rc.get('lines'):
                    _mm_rc['key'] = key
                    _mm_rc['cached'] = bool(_mm_rc.get('cached'))
                    if len(_mm_rc.get('phonetics') or []) != len(_mm_rc.get('lines') or []):
                        try:
                            lyrmod._attach_phonetics(_mm_rc)
                        except Exception:
                            pass
                    return _mm_rc
        except Exception:
            pass
        return _get_light_lyrics_non_ktv(item, q=q, force=force)

    def _clean_view(d, cached_flag):
        out = dict(d)
        out['key'] = key
        out['cached'] = bool(cached_flag)
        if out.get('lines') is not None:
            if not out.get('phonetics') or len(out.get('phonetics') or []) != len(out.get('lines') or []):
                out.pop('phon_ver', None)
                lyrmod._attach_phonetics(out)
        return out

    cur = lyrmod._read_cache(key)
    src_c = str((cur or {}).get('source') or '') if isinstance(cur, dict) else ''
    # 用户已固化(confirmed_by_user)：唯一权威值，任何播放/后台静默 force 刷新都不得覆盖（人工换源/重打轴/再次固化走其它入口）
    if isinstance(cur, dict) and cur.get('ok') and cur.get('lines') and cur.get('confirmed_by_user'):
        out = _clean_view(cur, True)
        out['smart_pending'] = False
        out['archive_hit'] = True
        return out
    # W17-L：已明确判定「未匹配到可靠原词（宁缺勿错）」终态保护：自动/播放路径直接复用，不再反复重配被弱相关曲库版覆盖；
    # 仅用户显式 force（重新匹配 / 一键生成）才重试
    if (not force) and isinstance(cur, dict) and cur.get('ok') and cur.get('lines') == [] \
            and str(cur.get('source') or '') == 'lyrics_unreliable':
        out = _clean_view(cur, True)
        out.update({'smart_pending': False, 'unreliable': True,
                    'notice': cur.get('notice') or '未匹配到可靠原词（宁缺勿错）',
                    'smart_note': cur.get('smart_note') or '此前已判定未匹配到可靠原词，保持提示不再反复重配'})
        return out
    _arc_g = None
    def _record_display(decision, extra_note=''):
        try:
            import lyric_archive as _arc_d
            rr = dict(cur or {})
            rr['decision'] = str(decision)
            rr['ok'] = bool((cur or {}).get('ok', True)) if isinstance(cur, dict) else False
            rr['cache_ts'] = float((cur or {}).get('ts') or 0) if isinstance(cur, dict) else 0.0
            if extra_note:
                rr['cache_health_note'] = extra_note
            _arc_d.record_result(key, _arc_d.OP_LYRIC_DISPLAY, rr, item=item, source='auto', manual=False)
        except Exception:
            pass
    # W15-A：鬼畜/电音/meme 视频自动路径优先本机 ASR 原句或明确标注不可靠，绝不套无关曲库原词
    try:
        _meme_info = lyrmod.detect_meme_video(item)
    except Exception:
        _meme_info = {'is_meme': False}
    _is_meme = bool(_meme_info.get('is_meme'))
    _manual_locked = bool(isinstance(cur, dict) and (cur.get('manual_aligned') or cur.get('manual_q') or cur.get('manual_search'))
                          and (cur.get('lines') or cur.get('confirmed_by_user')))
    # W15-A：识曲为纯音乐/伴奏版但视频是人声翻唱版本 → 不套用不相干歌词
    if isinstance(cur, dict) and cur.get('ok') and (cur.get('instrumental_conflict') or cur.get('source') == 'instrumental_conflict'):
        conf_out = dict(cur)
        conf_out.update({'smart_pending': False, 'lines': [], 'phonetics': [], 'instrumental_conflict': True,
                         'song_info': cur.get('song_info') or lyrmod._song_info_public(item)})
        _record_display('trusted')
        return _clean_view(conf_out, True)
    if not _manual_locked and not _is_meme:
        try:
            _conf_g = lyrmod._songid_conflict_info(item, cur if isinstance(cur, dict) else {'song_id_applied': True})
        except Exception:
            _conf_g = None
        if _conf_g:
            conf_out = lyrmod._instrumental_conflict_result(item, key)
            try:
                lyrmod._write_cache(key, dict(conf_out, cached=False))
            except Exception:
                pass
            _record_display('trusted')
            return _clean_view(conf_out, False)
    if not _manual_locked and _is_meme:
        if isinstance(cur, dict) and cur.get('ok') and cur.get('lines') and str(cur.get('source') or '') in (
                'asr_local', 'asr', 'bcut', 'bilibili', 'smart_mix'):
            out = _clean_view(cur, True)
            out.update({'smart_pending': False, 'meme': True, 'meme_kind': _meme_info.get('kind') or '鬼畜/电音/meme',
                        'unreliable': True, 'notice': cur.get('notice') or '鬼畜/电音/meme 视频：已使用本曲音频来源字幕（可能含空耳）'})
            _record_display('trusted')
            return out
        mres = lyrmod._meme_auto_result(item, None)
        mres['key'] = key
        mres['smart_pending'] = False
        if mres.get('ok') and not mres.get('cached'):
            try:
                lyrmod._write_cache(key, dict(mres, cached=False))
            except Exception:
                pass
        _record_display('trusted' if mres.get('lines') else 'suspect')
        return _clean_view(mres, bool(mres.get('cached')))
    # W15-A：纯音乐/无人声（标题/分区/识曲/ASR无持续人声/仅制作名单）→ 提示纯音乐+识曲歌名/专辑/作者，不硬配词
    if not _manual_locked:
        try:
            _ev_i, _ev_s, _ev_w = lyrmod._instrumental_evidence(item, cur if isinstance(cur, dict) else None)
        except Exception:
            _ev_i, _ev_s, _ev_w = False, '', ''
        if _ev_i:
            _ev_note = _ev_w if 'asr_no_vocal' in (_ev_s or '') else ''
            pm = lyrmod._pure_music_subtitle(item, _dur_h, evidence=_ev_s, note=_ev_note)
            pm['key'] = key
            pm['smart_pending'] = False
            try:
                lyrmod._write_cache(key, dict(pm, cached=False))
            except Exception:
                pass
            _record_display('trusted')
            return _clean_view(pm, False)
    # 档案命中（零开销）：上次显示判断为可信且缓存未变 → 直接复用；已固化字幕始终权威
    if not force and isinstance(cur, dict) and cur.get('ok') and cur.get('lines'):
        try:
            import lyric_archive as _arc_g
            _ent_c = _arc_g.get_entry(key, _arc_g.OP_LYRIC_CONFIRM, item)
            _ent_d = _arc_g.get_entry(key, _arc_g.OP_LYRIC_DISPLAY, item)
        except Exception:
            _ent_c = None
            _ent_d = None
        if _ent_c and (_ent_c.get('result') or {}).get('confirmed_by_user') and not cur.get('confirmed_by_user'):
            cur = dict(cur)
            cur['confirmed_by_user'] = True
            cur['manual_aligned'] = True
        if cur.get('confirmed_by_user'):
            out = _clean_view(cur, True)
            out['smart_pending'] = False
            out['archive_hit'] = True
            return out
        if (_ent_d and (_ent_d.get('result') or {}).get('decision') in ('trusted', 'trusted_confirmed')
                and abs(float((_ent_d.get('result') or {}).get('cache_ts') or 0) - float(cur.get('ts') or 0)) < 0.02):
            out = _clean_view(cur, True)
            out['smart_pending'] = False
            out['archive_hit'] = True
            return out

    # W13 多歌手/多歌曲混剪（Mashup / Remix / 梦幻联动）：命中已生成混剪缓存直接返回；否则走 mashup_lyric
    # （只读原词检索 + 本机已有 ASR，不跑新 GPU ASR），失败时返回 None 回落原流程
    try:
        import mashup_lyric as _mm_gsl
        if _mm_gsl.is_mashup_candidate(item) and _mm_gsl.should_take_precedence(item):
            _mm_r = _mm_gsl.lyrics_response(item, key, force=bool(force))
            if isinstance(_mm_r, dict):
                _mm_out = _clean_view(_mm_r, bool(_mm_r.get('cached')))
                _mm_out['smart_pending'] = False
                if _mm_out.get('cached'):
                    _record_display('trusted')
                return _mm_out
    except Exception:
        pass

    # 缓存健康体检：即使标了 smart_verified，现场版未重锚/末行覆盖 <55% 的短版缓存也不能直接信任
    _cur_health = ''
    _cur_content_note = ''
    _asr_health = []
    try:
        _cur_health = cache_timeline_health(cur, item, _dur_h, vtype, _title_of(item), _inst_h)
    except Exception:
        _cur_health = ''
    if not _cur_health:
        try:
            _cur_health = cache_coverage_health(cur, _dur_h, vtype, _title_of(item), _inst_h)
        except Exception:
            _cur_health = ''
    try:
        _asr_h = read_cached_asr(item, max_sec=0)
        if _asr_h and _asr_h.get('lines'):
            _asr_health = _asr_h.get('lines')
    except Exception:
        _asr_health = []
    if isinstance(cur, dict) and cur.get('lines') and _asr_health and not (cur.get('manual_q') or cur.get('manual_search')):
        try:
            _cur_content_note = cache_content_health(cur, _asr_health, _dur_h, _title_of(item), vtype, _inst_h)
            if _cur_content_note and not _cur_health:
                _cur_health = _cur_content_note
        except Exception:
            _cur_content_note = ''

    # 1) 高质量缓存：手动校对/用户固化、本引擎已音频核验、显式 verified_audio=True
    if not force and isinstance(cur, dict) and cur.get('ok') and isinstance(cur.get('lines'), list):
        if (cur.get('manual_aligned') or cur.get('confirmed_by_user') or cur.get('manual_q') or cur.get('manual_search')) and cur['lines']:
            _record_display('trusted_confirmed')
            out = _clean_view(cur, True)
            out['smart_pending'] = False
            return out
        if not _cur_health:
            # W15-A：档案显示该视频已跑过字幕生成且结果与当前缓存一致 → 上次已核验/已定型，不再重复后台任务
            try:
                import lyric_archive as _arc_g2
                _ent_gen = _arc_g2.get_entry(key, _arc_g2.OP_LYRIC_GEN)
                _gen_res = (_ent_gen or {}).get('result') or {}
                if (isinstance(_gen_res, dict) and _gen_res.get('ok')
                        and int(_gen_res.get('lines_count') or 0) == len(cur.get('lines') or [])
                        and (not _gen_res.get('source') or str(_gen_res.get('source') or '') == src_c)
                        and not _gen_res.get('timeline_suspect')):
                    _record_display('trusted')
                    out = _clean_view(cur, True)
                    out['smart_pending'] = False
                    out['archive_hit'] = True
                    out['archive_generated'] = True
                    return out
            except Exception:
                pass
            # W17-L：缓存体检健康且与本曲 ASR 实测吻合，或已按本曲人声逐句/锚点打轴/子集抽取 → 直接信任，
            # 不再每次播放都重复拉起后台生成（已播放过的视频仍反复匹配/生成的根因）。
            if (not _cur_content_note and cur.get('lines') and (
                    _asr_health or cur.get('linewise_aligned') or cur.get('cover_linear_fit')
                    or cur.get('subset_extracted')) and cur.get('time_ok', True)):
                _record_display('trusted')
                out = _clean_view(cur, True)
                out['smart_pending'] = False
                return out
            if cur.get('smart_verified') and (cur.get('time_ok', True) or (cur.get('source') == 'instrumental' and lyrmod._is_instrumental_like(item))):
                _record_display('trusted')
                out = _clean_view(cur, True)
                out['smart_pending'] = False
                return out
            if cur.get('verified') is True and cur.get('verified_audio') and cur.get('time_ok', True) and cur.get('lyric_ver') == ver:
                _record_display('trusted')
                out = _clean_view(cur, True)
                out['smart_pending'] = False
                return out
            # generic_title 下来自真实音频听写/智能拼接的字幕本身内容可信，直接展示
            if vtype == 'generic_title' and cur.get('source') in ('asr_local', 'smart_mix') and cur.get('lines') and cur.get('time_ok', True):
                _record_display('trusted')
                out = _clean_view(cur, True)
                out['smart_pending'] = False
                return out

    # 2) 已有缓存但未核验或可疑：不在前台死等，先给现有内容看，同时后台立即生成正确版本
    if not force and isinstance(cur, dict) and cur.get('ok') and cur.get('lines'):
        src_c = str(cur.get('source') or '')
        suspicious_reason = ''
        if _cur_health:
            suspicious_reason = _cur_health
        elif vtype == 'generic_title' and src_c not in ('smart_mix', 'asr_local', 'compilation'):
            suspicious_reason = '检测到当前是通用可视化标题，而缓存歌词来自标题曲库匹配（疑似错配《可视化》这类词），正在后台听音频重配'
        elif cur.get('time_ok') is False and not cur.get('linewise_aligned'):
            suspicious_reason = '当前缓存时间轴可信度未通过，正在后台按本曲人声重新对轴'
        else:
            suspicious_reason = '正在后台核验当前缓存歌词与本曲音频是否一致并精修时间轴'

        running = is_running(key)
        in_cd = (time.time() - _FAIL_TS.get(key, 0.0)) < 120.0
        _record_display('suspect', _cur_health or suspicious_reason)
        if cfg.get('auto_align_on_play', True) and (running or not in_cd):
            if not running:
                start_background(item, budget=cfg['budget'], manual_fast=False, force=False, follow_current=True)
                running = is_running(key)
            out = _clean_view(cur, True)
            out['smart_pending'] = bool(running)
            out['smart_reason'] = suspicious_reason if running else '后台字幕暂未完成，可点「生成字幕」重试'
            if _cur_health:
                out['time_ok'] = False
                out['timeline_suspect'] = True
                out['cache_health_note'] = _cur_health
            if _cur_content_note:
                out['content_suspect'] = True
            out['video_type'] = vtype
            out['video_type_label'] = label
            return out
        out = _clean_view(cur, True)
        out['smart_pending'] = False
        if _cur_health:
            out['time_ok'] = False
            out['timeline_suspect'] = True
            out['cache_health_note'] = _cur_health
        if _cur_content_note:
            out['content_suspect'] = True
        out['smart_note'] = str(cur.get('smart_note') or '后台智能核验暂未开启或未就绪')
        return out

    # 3) 无缓存或显式 force：generic_title 绝不查标题曲库词
    running = is_running(key)
    in_cd = (not force) and (time.time() - _FAIL_TS.get(key, 0.0)) < 120.0
    can_bg = bool(cfg.get('auto_align_on_play', True)) and (running or not in_cd)

    if vtype == 'generic_title':
        quick_asr = read_cached_asr(item, max_sec=0)
        init_lines = []
        if quick_asr and quick_asr.get('lines'):
            init_lines = _pure_asr_lines(_clean_asr_lines_local(quick_asr.get('lines'), quick_asr.get('lang') or ''))
        if not running and can_bg:
            start_background(item, budget=cfg['budget'], manual_fast=False, force=force, follow_current=True)
            running = is_running(key)
        res = {
            'ok': True, 'key': key,
            'source': 'asr_local' if init_lines else 'smart_pending',
            'source_name': '本机AI原声识别（后台对轴中）' if init_lines else '智能字幕引擎',
            'match': _title_of(item),
            'has_time': True, 'time_ok': True,
            'lines': init_lines, 'lyric_ver': ver,
            'smart_pending': bool(running),
            'smart_reason': '标题为通用可视化名称，正在后台识别音频中的真实歌曲并生成可靠时间轴',
            'video_type': vtype, 'video_type_label': label,
        }
        if init_lines:
            lyrmod._attach_phonetics(res)
        else:
            res['phonetics'] = []
        if not running:
            res['smart_pending'] = False
            res['smart_note'] = '后台自动任务暂未完成，可点击「生成字幕」立即生成'
        return res

    # 非 generic_title 无缓存：先做限时快速曲库首版（有缓存 ASR 时也可先出听写），后台随后做音频核验精修
    quick_res = None
    try:
        q_cands = _search_lrc_by_title(item, q=q, max_queries=2, max_songs=4, timeout_budget=8.0)
        dur = lyrmod._it_dur(item)
        _q_pool = []
        for c in q_cands:
            lines = _merge_strict_sorted(c['lines'], dur)
            _q_min = None
            try:
                _q_min = lyrmod.regular_cover_min_ratio(item, dur)
            except Exception:
                _q_min = None
            ok_v, _why = lyrmod._validate_lines(lines, dur, True, min_ratio=_q_min) if dur else (True, '')
            if not ok_v and not lines:
                continue
            # 若已有廉价语言探测缓存，顺带排除明显语种错配（不新跑 GPU 探测）
            lp = _read_json_file(os.path.join(lyrmod.LYRIC_DIR, _safe_key(key) + '.langprobe.json'))
            lang_ok = True
            if lp and lp.get('ok') and lp.get('lang') == 'ja' and int(lp.get('kana_cnt') or 0) >= 6 and lyrmod._title_lang_hint(item) != 'zh':
                kana_c, han_c, _hg, _lt = _count_scripts(' '.join(x[1] for x in lines))
                if kana_c <= 1 and han_c >= 10:
                    lang_ok = False
            if not lang_ok or lyrmod._candidate_script_version_block(item, lines, str(c.get('match') or '')):
                continue
            # 有缓存 ASR 时先做语种/内容重合核验，避免首版直接把同名错歌写给用户并落盘
            if _asr_health:
                try:
                    _sm_q, _ = lyrics_script_mismatch(lines, _asr_health, item=item)
                except Exception:
                    _sm_q = False
                if _sm_q:
                    continue
                try:
                    _unrel_q, _ = lyrmod.asr_lang_mismatch(lines, _asr_health, item)
                except Exception:
                    _unrel_q = False
                try:
                    _ov_q = content_overlap_score(lines, _asr_health)
                except Exception:
                    _ov_q = 1.0
                if _ov_q < 0.28 and not _unrel_q:
                    continue
            else:
                _ov_q = 1.0
            _q_pool.append((float(c.get('score') or 0) + _ov_q * 120.0, _ov_q, c, lines))
        if _q_pool:
            _q_pool.sort(key=lambda x: -x[0])
            _qsc, _qov, c, lines = _q_pool[0]
            quick_res = {
                'ok': True, 'key': key, 'source': c.get('source') or 'netease',
                'source_name': str(c.get('source_name') or '网易云音乐'),
                'match': c.get('match'), 'song_id': c.get('song_id'),
                'has_time': True, 'time_ok': True, 'lines': lines,
                'lyric_ver': ver, 'smart_verified': False,
            }
            if _asr_health:
                quick_res['asr_match'] = round(_qov, 3)
    except Exception:
        quick_res = None

    if quick_res:
        # 先写首版再启动后台，确保后台核验后的高质量版本最后落盘、不被前台首版反覆盖
        quick_res = lyrmod._finalize_and_cache(key, quick_res, lyrmod._it_dur(item), write=False)
        quick_res.pop('phonetics', None)
        quick_res.pop('phon_ver', None)
        lyrmod._attach_phonetics(quick_res)
        lyrmod._write_cache(key, dict(quick_res, cached=False))
        if not running and can_bg:
            start_background(item, budget=cfg['budget'], manual_fast=False, force=False, follow_current=True)
            running = is_running(key)
        out = dict(quick_res)
        out['cached'] = False
        out['smart_pending'] = bool(running)
        out['video_type'] = vtype
        out['video_type_label'] = label
        try:
            import lyric_archive as _arc_q
            _arc_q.record_result(key, _arc_q.OP_LYRIC_DISPLAY,
                                 dict(out, decision=('suspect' if running else 'quick_first'), cache_ts=float(out.get('ts') or 0)),
                                 item=item, source='auto', manual=False)
        except Exception:
            pass
        return out

    # 快速曲库未命中：后台智能任务已经在跑或立即拉起，前台先返回现成 ASR（若有）或 pending 状态
    quick_asr = read_cached_asr(item, max_sec=0)
    init_lines = []
    if quick_asr and quick_asr.get('lines'):
        init_lines = _pure_asr_lines(_clean_asr_lines_local(quick_asr.get('lines'), quick_asr.get('lang') or ''))
    if not running and can_bg:
        start_background(item, budget=cfg['budget'], manual_fast=False, force=force, follow_current=True)
        running = is_running(key)
    # force 且原先有可用缓存时，首版失败也先退回原缓存供查看
    if not init_lines and isinstance(cur, dict) and cur.get('lines'):
        out = _clean_view(cur, True)
        out['smart_pending'] = bool(running)
        return out
    res = {
        'ok': True, 'key': key,
        'source': 'asr_local' if init_lines else 'smart_pending',
        'source_name': '本机AI原声识别（后台匹配原词中）' if init_lines else '智能字幕引擎',
        'match': _title_of(item), 'has_time': True, 'time_ok': True,
        'lines': init_lines, 'lyric_ver': ver, 'smart_pending': bool(running),
        'video_type': vtype, 'video_type_label': label,
    }
    if init_lines:
        lyrmod._attach_phonetics(res)
    else:
        res['phonetics'] = []
    if not running:
        res['smart_pending'] = False
        err_st = get_smart_status(key)
        res['smart_note'] = err_st.get('error') or '后台暂未生成成功，可点击「生成字幕」重试'
    return res
