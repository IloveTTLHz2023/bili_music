# -*- coding: utf-8 -*-
"""听歌适宜度统一分类器（只读原型，供审计/自测；不修改任何生产文件）。

【v2 双维度模型】按用户 2026-12-27 最新澄清修订：
  判断核心是“音频主体是不是音乐”，而不是“画面体裁是不是 MV”。
    - MAD / GMV / AMV / MMD / 手书 / 音MAD / 鬼畜调教 等只要音频主体是音乐/歌声，
      默认听歌白名单（normal_listen 场景）放行（比 v1 更宽泛）。
    - 通话/播客/访谈/课程/纪录片/纯说话 等音频不是音乐的内容默认拒绝。
  同时独立评估画面维度 visual_kind，用于“桌面背景/屏保”场景：
    - wallpaper_screensaver 场景只选“音频是音乐 且 画面炫酷”的视频（MV/Live/MAD/AMV/GMV/
      MMD/手书/燃向混剪/舞蹈舞台），静态歌词/专辑图/人物谈话默认不优先/排除，用户可在
      屏保风格（visual_style）里手动开启。
    - karaoke 场景保持严格：仅人声歌曲 + 歌词/字幕条件，不因 normal 放宽而放宽。

输出（双维度）：
  audio_kind（6 类）:
    music_vocal          人声歌曲/翻唱/歌名曲子/带歌声的 MAD·GMV·MMD·手书 等
    music_instrumental   纯音乐/演奏/钢琴/器乐/纯 BGM（纯伴奏单列 signals.accomp_only）
    music_rhythm_edit    音乐主导的音MAD/鬼畜调教/混音/踩点节奏向剪辑（audio 主体是音乐）
    podcast_talk         播客/电台/有声书/有声小说/访谈/杂谈/实况/攻略/纪录片/朗读/台词向 等说话类
    tutorial_asmr        教程/教学/建模制作展示/ASMR/白噪音/助眠/环境音
    unknown              证据不足（默认只在用户手动点播/手动加入时允许）
  visual_kind（6 类）:
    mv_live              MV/PV/官方 MV/Live/现场/演唱会/带字幕的演唱视频
    montage              MAD/AMV/GMV/MMD/手书/CG 混剪/燃向/踩点/鬼畜调教 画面
    dance_performance    舞蹈/翻跳/宅舞/编舞/MMD 舞蹈
    static_lyric         静态歌词/动态歌词/歌词版/专辑图/封面/纯音频/串烧歌单画面
    talk_capture         人物谈话/口播/访谈/杂谈/教程/实拍/录屏
    unknown              无明确画面线索
  兼容字段（只用于日志/旧前端展示，不再参与 gate）：
    category / subtype    旧 7 类标签（music_song/mv/instrumental/medley_mix/podcast_radio/
                          talk_other/unknown）由双维度派生。

【场景策略】（scenes.*，存储于 ui_prefs.json 的 bm_listening_filter_v1 字符串键，v2）
  normal_listen          默认：audio_kind ∈ {music_vocal, music_instrumental, music_rhythm_edit} 放行，
                         画面不限（visual_style.mode='any_visual'）。
  wallpaper_screensaver  默认：audio 必须是 music_*，且 visual 属于“炫酷画面”
                         {mv_live, montage, dance_performance}；static_lyric / talk_capture /
                         unknown 默认排除，可在 visual_style.allow 手动打开；prefer_order 用于排序。
                         谈话类画面随 podcast_talk 音频开关放行（打开播客才会出现）。
  karaoke                固定严格：audio_kind 必须是 music_vocal、非纯音乐/纯伴奏、
                         且满足歌词/字幕条件（标题/标签歌词字幕词、lyrics 证据、hard_subs 标记）；
                         不可通过 normal 的类别开关或白名单放宽。

【入口 → 场景映射】
  daily / mood / random_next / prefill / auto_add / theme_playlist / recommend_page / prefetch
      → normal_listen
  wallpaper（含 screensaver / screensaver_playlist / pmwall 别名）
      → wallpaper_screensaver
  karaoke（含 ktv / pmkara 别名）
      → karaoke

信号优先级：
  黑名单 > 白名单 > 场景 gate（normal/wallpaper） / KTV 严格条件 > 来源纳入（仅提升 audio unknown）
  用户行为（播放次数/完播/收藏/点赞）只做展示与置信度，绝不把 podcast_talk / tutorial_asmr /
  unknown 洗白为可自动播放。

复用（不重复造规则）：
  - music_detect: CORE_MUSIC_TIDS, EXT_ZONE_BASE, TAG_WEIGHTS, TITLE_MUSIC_RX, HARD_REJECT_RX,
    SOFT_REJECT_WORDS, GHOST_WORDS, MIX_COLLECTION_RX, parse_sec, score_music
"""
import copy
import json
import os
import re

try:
    import music_detect as md  # 复用生产规则；若导入失败会给出明确错误
except Exception as _e:  # pragma: no cover
    md = None
    _MD_IMPORT_ERROR = _e

AUDIO_KINDS = ('music_vocal', 'music_instrumental', 'music_rhythm_edit',
               'podcast_talk', 'tutorial_asmr', 'unknown')
AUDIO_LABELS = {
    'music_vocal': '人声歌曲/带歌音乐视频',
    'music_instrumental': '纯音乐/演奏/器乐',
    'music_rhythm_edit': '音乐主导音MAD/鬼畜调教/混音踩点',
    'podcast_talk': '播客/访谈/杂谈/朗读/台词等说话类',
    'tutorial_asmr': '教程/攻略/制作展示/ASMR/助眠',
    'unknown': '待定（证据不足，仅手动播放）',
}
MUSIC_AUDIO_KINDS = ('music_vocal', 'music_instrumental', 'music_rhythm_edit')

VISUAL_KINDS = ('mv_live', 'montage', 'dance_performance', 'static_lyric', 'talk_capture', 'unknown')
VISUAL_LABELS = {
    'mv_live': 'MV/PV/官方MV/Live/现场/演唱',
    'montage': 'MAD/AMV/GMV/MMD/手书/CG混剪/燃向/鬼畜',
    'dance_performance': '舞蹈/翻跳/宅舞/编舞/MMD舞蹈',
    'static_lyric': '静态歌词/歌词版/专辑图/纯音频/歌单',
    'talk_capture': '人物谈话/口播/访谈/杂谈/教程实拍',
    'unknown': '未知画面',
}

SCENES = ('normal_listen', 'wallpaper_screensaver', 'karaoke')
SCENE_LABELS = {
    'normal_listen': '日常听歌（每日推荐/情绪歌单/随机下一首/自动补队/预取）',
    'wallpaper_screensaver': '桌面背景/屏保歌单',
    'karaoke': 'KTV（严格人声歌曲+歌词/字幕）',
}

# 旧 v1 7 类（兼容展示；不再参与 gate）
CATEGORIES = ('music_song', 'mv', 'instrumental', 'medley_mix', 'podcast_radio', 'talk_other', 'unknown')
CATEGORY_LABELS = {
    'music_song': '音乐歌曲', 'mv': 'MV/歌曲视频', 'instrumental': '纯音乐/演奏',
    'medley_mix': '串烧/长合集', 'podcast_radio': '播客/电台/有声书',
    'talk_other': '杂谈/攻略/教程等', 'unknown': '待定（仅手动播放）',
}

# 旧 v1 categories 键 → 新 audio_kind 的迁移映射（兼容旧前端/旧 ui_prefs）
_LEGACY_CAT_TO_AUDIO = {
    'music_song': ('music_vocal',),
    'mv': ('music_vocal',),
    'instrumental': ('music_instrumental',),
    'medley_mix': ('music_vocal', 'music_instrumental'),
    'podcast_radio': ('podcast_talk',),
    'talk_other': ('tutorial_asmr', 'podcast_talk'),
    'unknown': ('unknown',),
}

# ---------------------------------------------------------------------------
# 偏好（存储于 ui_prefs.json 的 bm_listening_filter_v1 字符串键；缺省即默认值）
# ---------------------------------------------------------------------------
PREF_KEY = 'bm_listening_filter_v1'
PREF_VERSION = 2

_AUDIO_DEFAULT = {
    'music_vocal': True, 'music_instrumental': True, 'music_rhythm_edit': True,
    'podcast_talk': False, 'tutorial_asmr': False, 'unknown': False,
}
_ALL_VISUAL = {k: True for k in VISUAL_KINDS}
_WALL_VISUAL_COOL = {
    'mv_live': True, 'montage': True, 'dance_performance': True,
    'static_lyric': False, 'talk_capture': False, 'unknown': False,
}
_VISUAL_PREFER_ORDER = ['mv_live', 'dance_performance', 'montage', 'static_lyric', 'talk_capture', 'unknown']

DEFAULT_PREFS = {
    'v': PREF_VERSION,
    'enabled': True,
    'default_scene': 'normal_listen',
    # 场景档案：
    #   audio_kinds  该场景允许的音频类别
    #   visual_style 画面风格：
    #       mode: 'any_visual'（画面不限）| 'cool_music_only'（只按 allow 选画面）
    #       allow: {visual_kind: bool} 屏保风格手动开关（静态歌词/谈话等默认关）
    #       prefer_order: 排序优先级（越靠前越优先作为背景）
    'scenes': {
        'normal_listen': {
            'audio_kinds': dict(_AUDIO_DEFAULT),
            'visual_style': {'mode': 'any_visual', 'allow': dict(_ALL_VISUAL),
                             'prefer_order': list(_VISUAL_PREFER_ORDER)},
        },
        'wallpaper_screensaver': {
            'audio_kinds': dict(_AUDIO_DEFAULT),
            'visual_style': {'mode': 'cool_music_only', 'allow': dict(_WALL_VISUAL_COOL),
                             'prefer_order': list(_VISUAL_PREFER_ORDER)},
        },
        'karaoke': {
            # 固定严格，normalize 时会强制保持（不接受放宽）
            'strict_vocal': True,
            'require_lyric_or_subtitle': True,
            'audio_kinds': {'music_vocal': True, 'music_instrumental': False, 'music_rhythm_edit': False,
                            'podcast_talk': False, 'tutorial_asmr': False, 'unknown': False},
        },
    },
    'medley': {'max_duration_sec': 14400, 'require_song_signal': True},
    # “纳入我的收藏夹/稍后再看/喜欢”：只把 audio unknown 升级为可自动播放（normal_listen 场景），
    # 不直接放过播客/杂谈/教程（那些仍需打开对应音频类别或加白名单）
    'sources': {
        'include_favorite_folders': False, 'favorite_folders': [],
        'include_watchlater': False, 'include_liked': False,
    },
    # 显式白名单/黑名单（黑名单优先）：UP 名 / 标题关键词子串 / BV 号
    'whitelist': {'uppers': [], 'keywords': [], 'bvids': []},
    'blacklist': {'uppers': [], 'keywords': [], 'bvids': []},
    # 用户自定义分类：enabled 的自定义分类可额外开启某些音频/画面类别并加入白名单
    # 例：{"id":"my_pod","name":"我喜欢的播客","enabled":true,"enable_audio_kinds":["podcast_talk"],
    #      "enable_visual_kinds":[],"uppers":["某某电台"],"keywords":["深夜电台"],"bvids":[],"folders":[]}
    # 例：{"id":"my_lyric","name":"屏保静态歌词","enabled":true,"enable_audio_kinds":[],
    #      "enable_visual_kinds":["static_lyric"],"uppers":[],"keywords":["动态歌词"],"bvids":[],"folders":[]}
    'user_categories': [],
    # 各自动管线是否启用（都是最后一道 gate 之外的“总闸”；默认全开）
    'entries': {
        'daily': True, 'mood': True, 'wallpaper': True, 'karaoke': True, 'auto_add': True,
        'random_next': True, 'prefill': True, 'prefetch': True, 'theme_playlist': True,
        'recommend_page': True,
    },
}

ENTRY_KEYS = tuple(DEFAULT_PREFS['entries'].keys())

# 入口 → 场景（未列出的入口按 prefs['default_scene'] = normal_listen）
ENTRY_SCENES = {
    'daily': 'normal_listen', 'mood': 'normal_listen', 'random_next': 'normal_listen',
    'prefill': 'normal_listen', 'auto_add': 'normal_listen', 'theme_playlist': 'normal_listen',
    'recommend_page': 'normal_listen', 'prefetch': 'normal_listen',
    'lyrics_prefetch': 'normal_listen', 'song_id_prefetch': 'normal_listen',
    'cloud_asr_prefetch': 'normal_listen', 'pregen_sync': 'normal_listen',
    'wallpaper': 'wallpaper_screensaver', 'screensaver': 'wallpaper_screensaver',
    'screensaver_playlist': 'wallpaper_screensaver', 'pmwall': 'wallpaper_screensaver',
    'karaoke': 'karaoke', 'ktv': 'karaoke', 'pmkara': 'karaoke',
}


class _MissingMD(RuntimeError):
    pass


def _ensure_md():
    global md, _MD_IMPORT_ERROR
    if md is not None:
        return md
    # 允许通过环境变量 BM_PROD_DIR 指定生产目录（只读导入，配合 python -B 不写 __pycache__）
    p = (os.environ.get('BM_PROD_DIR') or '').strip()
    if p:
        import sys
        if p not in sys.path:
            sys.path.insert(0, p)
        try:
            import music_detect as _md
            md = _md
            return md
        except Exception as e:  # pragma: no cover
            _MD_IMPORT_ERROR = e
    raise _MissingMD('无法导入 music_detect（请把生产目录加入 sys.path 或用 BM_PROD_DIR 指定；原错误：%r）'
                     % (_MD_IMPORT_ERROR,))


def default_prefs():
    return copy.deepcopy(DEFAULT_PREFS)


def _str_list(v, limit=500):
    out, seen = [], set()
    if isinstance(v, str):
        v = [x for x in re.split(r'[\n,，;；]+', v)]
    if not isinstance(v, (list, tuple)):
        return []
    for x in v:
        s = str(x or '').strip()
        if not s or s in seen:
            continue
        seen.add(s)
        out.append(s[:120])
        if len(out) >= limit:
            break
    return out


def _norm_upper(u):
    return re.sub(r'\s+', '', str(u or '')).lower()


def _norm_bv(k):
    s = str(k or '').strip()
    return s.split('#', 1)[0]


def _bool(v):
    if isinstance(v, str):
        return v.strip().lower() in ('1', 'true', 'yes', 'on', 'y')
    return bool(v)


def _merge_bool_map(dst, src, allowed_keys):
    if isinstance(src, dict):
        for k in allowed_keys:
            if k in src:
                dst[k] = _bool(src[k])


def _norm_prefer_order(v):
    out = []
    if isinstance(v, (list, tuple)):
        for x in v:
            s = str(x or '').strip()
            if s in VISUAL_KINDS and s not in out:
                out.append(s)
    for s in _VISUAL_PREFER_ORDER:
        if s not in out:
            out.append(s)
    return out


def _normalize_scene_profile(dst, raw):
    if not isinstance(raw, dict):
        return
    _merge_bool_map(dst['audio_kinds'], raw.get('audio_kinds'), AUDIO_KINDS)
    vs = raw.get('visual_style')
    if isinstance(vs, dict):
        mode = str(vs.get('mode') or '').strip()
        if mode in ('any_visual', 'cool_music_only'):
            dst['visual_style']['mode'] = mode
        _merge_bool_map(dst['visual_style']['allow'], vs.get('allow'), VISUAL_KINDS)
        dst['visual_style']['prefer_order'] = _norm_prefer_order(vs.get('prefer_order'))
    # 兼容旧式写法：visual_styles 直接是 {visual_kind: bool}
    if isinstance(raw.get('visual_styles'), dict):
        _merge_bool_map(dst['visual_style']['allow'], raw.get('visual_styles'), VISUAL_KINDS)
        if 'mode' not in raw:
            dst['visual_style']['mode'] = 'cool_music_only'
    # 旧 v1 categories（仅在场景内嵌时兜底，等价旧语义）
    if isinstance(raw.get('categories'), dict):
        cats = raw.get('categories')
        for ak in AUDIO_KINDS:
            dst['audio_kinds'][ak] = False
        for ck in CATEGORIES:
            if ck in cats and _bool(cats[ck]):
                for ak in _LEGACY_CAT_TO_AUDIO.get(ck, ()):
                    dst['audio_kinds'][ak] = True
        if _bool(cats.get('mv', False)):
            dst['visual_style']['allow']['montage'] = True


def normalize_prefs(raw):
    """把 None / JSON 字符串 / dict 归一化为完整偏好（不认识的字段忽略，缺失补默认，旧 v1 字段兼容迁移）。"""
    d = default_prefs()
    if raw is None or raw == '':
        return d
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return d
    if not isinstance(raw, dict):
        return d
    if 'enabled' in raw:
        d['enabled'] = _bool(raw.get('enabled'))
    if str(raw.get('default_scene') or '') in ('normal_listen', 'wallpaper_screensaver', 'karaoke'):
        d['default_scene'] = str(raw.get('default_scene'))

    scenes = raw.get('scenes')
    if isinstance(scenes, dict):
        _normalize_scene_profile(d['scenes']['normal_listen'], scenes.get('normal_listen'))
        _normalize_scene_profile(d['scenes']['wallpaper_screensaver'], scenes.get('wallpaper_screensaver'))
    # 旧 v1：顶层 categories → normal_listen.audio_kinds（未提供 scenes 时才迁移）
    if 'categories' in raw and not isinstance(scenes, dict):
        cats = raw.get('categories')
        if isinstance(cats, dict):
            for ak in AUDIO_KINDS:
                d['scenes']['normal_listen']['audio_kinds'][ak] = False
            for ck in CATEGORIES:
                if ck in cats and _bool(cats[ck]):
                    for ak in _LEGACY_CAT_TO_AUDIO.get(ck, ()):
                        d['scenes']['normal_listen']['audio_kinds'][ak] = True

    # karaoke 固定严格：任何输入都不能放宽（只能通过 entries.karaoke 关掉整个入口）
    d['scenes']['karaoke'] = copy.deepcopy(DEFAULT_PREFS['scenes']['karaoke'])

    med = raw.get('medley')
    if isinstance(med, dict):
        if 'max_duration_sec' in med:
            try:
                d['medley']['max_duration_sec'] = max(60, min(86400, int(med.get('max_duration_sec'))))
            except Exception:
                pass
        if 'require_song_signal' in med:
            d['medley']['require_song_signal'] = _bool(med.get('require_song_signal'))
    src = raw.get('sources')
    if isinstance(src, dict):
        for k in ('include_favorite_folders', 'include_watchlater', 'include_liked'):
            if k in src:
                d['sources'][k] = _bool(src[k])
        d['sources']['favorite_folders'] = _str_list(src.get('favorite_folders'), 80)
    for lk in ('whitelist', 'blacklist'):
        lv = raw.get(lk)
        if isinstance(lv, dict):
            d[lk]['uppers'] = _str_list(lv.get('uppers'), 300)
            d[lk]['keywords'] = _str_list(lv.get('keywords'), 300)
            d[lk]['bvids'] = [_norm_bv(x) for x in _str_list(lv.get('bvids'), 500) if x]
    uc = raw.get('user_categories')
    if isinstance(uc, list):
        out = []
        for c in uc[:40]:
            if not isinstance(c, dict):
                continue
            ea = [x for x in _str_list(c.get('enable_audio_kinds'), 20) if x in AUDIO_KINDS]
            ev = [x for x in _str_list(c.get('enable_visual_kinds'), 20) if x in VISUAL_KINDS]
            # 旧 v1 enable_categories 迁移
            for lc in _str_list(c.get('enable_categories'), 20):
                for ak in _LEGACY_CAT_TO_AUDIO.get(lc, ()):
                    if ak not in ea:
                        ea.append(ak)
            out.append({
                'id': str(c.get('id') or ('uc_%d' % (len(out) + 1)))[:40],
                'name': str(c.get('name') or '未命名分类')[:60],
                'enabled': _bool(c.get('enabled', True)),
                'enable_audio_kinds': ea,
                'enable_visual_kinds': ev,
                'uppers': _str_list(c.get('uppers'), 200),
                'keywords': _str_list(c.get('keywords'), 200),
                'bvids': [_norm_bv(x) for x in _str_list(c.get('bvids'), 300) if x],
                'folders': _str_list(c.get('folders'), 80),
            })
        d['user_categories'] = out
    ent = raw.get('entries')
    if isinstance(ent, dict):
        for k in ENTRY_KEYS:
            if k in ent:
                d['entries'][k] = _bool(ent[k])
    return d


def prefs_from_ui_prefs(ui_map):
    """从 ui_prefs.json 的 {key: str} 映射解析偏好（缺省返回默认）。"""
    raw = None
    if isinstance(ui_map, dict):
        raw = ui_map.get(PREF_KEY)
    return normalize_prefs(raw)


def dump_prefs(prefs):
    """序列化为 ui_prefs 可存字符串（供前端/后端保存；注意 ui_prefs 单键上限约 30000 字符）。"""
    return json.dumps(normalize_prefs(prefs), ensure_ascii=False, separators=(',', ':'))


# ---------------------------------------------------------------------------
# 规则常量：从 play_modes / v1 迁移保留
# ---------------------------------------------------------------------------
_EXTRA_REJECT_RX = re.compile(
    r'(游戏实况|实况解说|游戏解说|实况流程|全流程|解说：|解说:|游戏杂谈|杂谈|开箱|录播|直播回放|直播录像|'
    r'直播实况|台词向|台词|配音向|配音剧|配音版|双语配音|配音秀|配音演员|相声|脱口秀|测评|评测|乐评|reaction|排行榜|盘点|教程|教学|配布|素材下载|'
    r'网盘转载|BB素材|绿幕素材|绿幕|抠图素材|动态壁纸素材|手机壁纸|动态壁纸|wallpaper\s*engine)', re.I)

_ACCOMP_ONLY_RX = re.compile(
    r'(纯伴奏|无人声伴奏|消音伴奏|卡拉\s*ok\s*伴奏|KTV伴奏|官方伴奏|伴奏版|伴奏带|off\s*vocal|instrumental\s*ver)',
    re.I)

_MEDLEY_RX = re.compile(
    r'(串烧|串烧合集|歌曲合集|歌单合集|热歌合集|歌曲合辑|合集串烧|组曲|连唱|连播|歌单|多首连|一小时.*(?:歌|唱)|'
    r'\d+\s*首|playlist|medley|nonstop|non-stop|\d+小时.*(?:歌|唱)|合集|合辑|合輯|精选集|精選|精选|一口气听完|'
    r'氛围音乐|氛圍音樂|迷幻电子|迷幻電子|'
    r'(?:top|TOP|Top)\s*\d+|年度.*(?:top|top\d+|歌曲|金曲|神曲)|听个够)', re.I)

_MV_HINT_RX = re.compile(r'(?<![a-zA-Z])(?:mv|pv)(?![a-zA-Z])|官方\s*mv|music\s*video', re.I)

# 说话类长音频（播客/电台/有声书/曲艺/访谈/朗读）——强信号，命中即 podcast_talk
_PODCAST_STRONG_RX = re.compile(
    r'(播客|podcast|有声书|有声剧|有声小说|听书(?!人)|广播剧|评书|相声|脱口秀|单口喜剧|访谈节目|圆桌派|圆桌讨论|'
    r'夜话|情感电台|深夜电台|午夜电台|电台节目|广播节目|radio\s*show|'
    r'全文朗读|朗读|朗诵|诵读|'
    r'本期节目|下期再见|欢迎收听|主播[:：]|本期嘉宾)', re.I)

# 集数标记：单独出现不足以判播客（歌曲合集常带“第二期”），需配合电台/播客分区、无歌曲证据或弱电台词
_EPISODE_RX = re.compile(r'(第\s*[0-9一二三四五六七八九十百]+\s*[期集]|(?<![a-zA-Z])(?:vol|ep)\.?\s*\d+)', re.I)

# 闲聊/资讯/非听歌（一票否决级；盘点/排行榜/TOP 不在此列，由串烧豁免处理）
_TALK_KILL_RX = re.compile(
    r'(杂谈|闲聊|聊天室|聊一聊|聊聊|对谈|对话节目|访谈|采访|茶话会|锐评|吐槽|解说|攻略|实况|公开课|讲座|'
    r'科普|试吃|探店|开箱|vlog|直播回放|直播录像|录播|全程回放|新闻|资讯|早报|速报|发布会|'
    r'纪录片|纪实|口播|讲解|精读|导读|课程|网课|读书|游玩|游玩体验|游戏体验|'
    r'剧情向|剧情解说|电影解说|剧集解说|影评|书评|讲书|说书|详解|解析|'
    r'reaction|反应视频|教程|教学|零基础|手把手|怎么剪|怎么做|如何制作|从0开始|工作流|剪映|'
    r'编曲教程|混音教程|乐理|音乐课|钢琴课|吉他课|第\s*[0-9一二三四五六七八九十]+\s*课|'
    r'游戏日常|游戏直播|游戏录像|实机演示|试玩|测评|评测)', re.I)

_SOFT_TALK_RX = re.compile(r'(盘点|排行榜|top\s*\d+|榜单|排行|剧情|游戏|挑战|娱乐|搞笑|沙雕|吐槽|整活)', re.I)

# 鬼畜/整活词：在“鬼畜/音MAD/鬼畜调教”等音乐主导场景下不算说话类（音频主体是音乐）
_GHOST_WORD_RX = re.compile(r'(鬼畜|音\s*mad|ytpmv)', re.I)
_GHOST_MUSIC_RX = re.compile(
    r'(单曲|歌曲|原曲|翻唱|填词|调教|音\s*mad|混音|remix|mashup|电音|洗脑循环|洗脑|神曲|燃曲|战歌|bgm|音乐|'
    r'小曲|の曲|主题曲|原创曲|术曲|op|ed|循环)', re.I)

# 歌曲标题上下文（用来区分《XX》到底是歌名还是游戏/动画/电影名）
_SONG_CONTEXT_RX = re.compile(
    r'(翻唱|cover|歌曲|单曲|原创曲|原唱|主题曲|片头曲|片尾曲|插曲|印象曲|角色歌|之歌|金曲|神曲|燃曲|战歌|'
    r'情歌|甜歌|演唱|歌姬|音乐|remix|改编|填词|完整版|纯享|无损|音质|歌词|字幕|'
    r'(?<![a-zA-Z])(?:op|ed|ost|pv|mv)(?![a-zA-Z])|ai\s*(?:音乐|翻唱|歌曲|歌手|声线|cover)|初音|vocaloid|虚拟歌姬|'
    r'演奏|纯音乐|钢琴|吉他|合唱|唱|版)', re.I)

# 明确的“歌曲名”标题词（强信号）
_SONG_TITLE_RX = re.compile(
    r'(翻唱|cover|歌曲|单曲|原创曲|原唱|主题曲|片头曲|片尾曲|插曲|印象曲|角色歌|之歌|金曲|神曲|燃曲|战歌|情歌|'
    r'演唱|歌姬|小曲|术曲|(?<![a-zA-Z])(?:op|ed|ost)(?![a-zA-Z])|原声|remix|改编|填词|戏腔|'
    r'×\s*0\.\d+|(?<![a-zA-Z])0\.\d+\s*x|slowed|reverb|nightcore|升\s*\d*\s*key|升调|降调)', re.I)

# 无分区/无标签元数据（如自建歌单/K歌歌单旧条目）时，仅凭标题放宽的歌曲词
_TITLE_ONLY_MUSIC_RX = re.compile(
    r'(歌曲|音乐|唱|歌|曲|神曲|金曲|燃曲|战歌|翻唱|cover|歌词|完整版|纯享|无损|高音质|原声|ost|bgm|remix|改编|'
    r'演奏|钢琴|吉他|dj|串烧|歌单|合集|合辑|(?<![a-zA-Z])(?:mv|pv|op|ed)(?![a-zA-Z]))', re.I)

# “串烧/合集”词里带这些才算“歌曲类合集”（否则只是普通合集，不自动当听歌）
_MEDLEY_SONG_RX = re.compile(
    r'(串烧|组曲|medley|nonstop|non-stop|连唱|连播|歌曲|歌单|热歌|金曲|神曲|音乐|bgm|纯音乐|古风|电音|'
    r'战歌|燃曲|dj|remix|playlist|听个够|一口气听完|\d+\s*首|超长待机|超长|听|唱|'
    r'citypop|city\s*pop|vaporwave|蒸汽波|funk|jazz|爵士|民谣|摇滚|古典|r&b|hip-?hop|说唱|disco|funk|舞曲|钢琴曲|'
    r'合輯|合辑|氛围|氛圍|迷幻)', re.I)

_RADIO_WEAK_RX = re.compile(r'(电台|radio|(?<![a-zA-Z])fm(?![a-zA-Z])|广播|调频)', re.I)

# 分区（tid / tname）
_EXT_ZONE_TIDS = {121: 'GMV', 24: 'AMV', 25: 'MMD', 47: '手书', 27: '动画综合', 183: '影视混剪', 267: '电台'}
_GMV_TIDS = {121}
_AMV_MMD_ZONE_TIDS = {24, 25, 47}      # 音乐二创区：MAD/AMV、MMD、手书
_MIXCUT_ZONE_TIDS = {27, 183}           # 动画综合/影视混剪
_GHOST_TIDS = {22}                      # 鬼畜调教（观测到 tid=22）
_SOFT_MUSIC_TIDS = {244, 267}           # 音乐教学 / 电台：可能是歌，也可能是课/节目
_SOFT_MUSIC_TNAMES = {'电台', '音乐教学'}
_MUSIC_TNAMES = {'音乐', '原创音乐', '音乐现场', 'VOCALOID·UTAU', '翻唱', '演奏', '音乐综合', 'MV',
                 '乐评盘点', 'AI音乐'}

# 明确的“歌曲/音乐”词（用于强信号与二创区判别）
_SONG_WORD_RX = re.compile(
    r'(翻唱|cover|歌曲|单曲|原创曲|原唱|主题曲|片头曲|片尾曲|插曲|印象曲|角色歌|小曲|术曲|'
    r'(?<![a-zA-Z])(?:op|ed|ost)(?![a-zA-Z])|原声|纯音乐|轻音乐|钢琴|吉他|指弹|演奏|器乐|伴奏|remix|改编|电音|'
    r'vocaloid|虚拟歌姬|初音|洛天依|梦之结唱|夢ノ結唱|synthv|utau|歌姬|唱|'
    r'歌词|字幕|官方\s*mv|(?<![a-zA-Z])mv(?![a-zA-Z])|(?<![a-zA-Z])pv(?![a-zA-Z])|'
    r'舞曲|舞蹈曲|mmd|手书|amv)', re.I)

_INSTRUMENTAL_RX = re.compile(
    r'(纯音乐|纯器乐|轻音乐|钢琴曲|钢琴|指弹|小提琴|大提琴|古筝|二胡|笛子|八音盒|器乐|演奏|'
    r'instrumental|lofi|lo-fi|bgm|背景音乐|轻音|音乐可视化)', re.I)

# 官方 MV / PV 强信号（画面维度用）
_MV_HINT_STRONG_RX = re.compile(
    r'(官方\s*mv|official\s*(?:mv|music\s*video|video)|music\s*video|完整版\s*mv|高清\s*mv|4k\s*修复.*mv|'
    r'(?<![a-zA-Z])mv(?![a-zA-Z])|(?<![a-zA-Z])pv(?![a-zA-Z])|pv\s*付|mv\s*付|【[^】]*?(?:mv|pv)[^】]*】)', re.I)

# 画面维度：舞蹈 / 现场 / 静态歌词专辑图 / 字幕
_DANCE_RX = re.compile(
    r'(舞蹈|翻跳|宅舞|编舞|舞见|群舞|歌舞|跳舞|(?<![a-zA-Z])dance(?![a-zA-Z])|mmd\s*舞蹈|舞蹈版|练舞|随舞)', re.I)
_LIVE_RX = re.compile(
    r'(?<![a-zA-Z])live(?![a-zA-Z])|现场|演唱会|音乐会|音乐节|舞台|打歌|直拍|公演|巡演|'
    r'(?<![a-zA-Z])tour(?![a-zA-Z])|concert|舞台纯享|歌会|arena', re.I)
_STATIC_LYRIC_RX = re.compile(
    r'(歌词版|动态歌词|静态歌词|纯歌词|歌词视频|歌词向|lyrics?\s*video|lyric\s*video|lrc|一图流|单图流|静态画面|'
    r'专辑图|专辑封面|专辑正图|专辑曲|封面版|纯音频|音频版|audio\s*only|黑胶唱片|唱片封面|歌单封面)', re.I)
_SUBBED_RX = re.compile(r'(字幕|中字|中日字幕|中英字幕|双语字幕|中俄字幕)', re.I)

# 画面维度：混剪/蒙太奇
_VISUAL_MONTAGE_RX = re.compile(
    r'(?<![a-zA-Z])(mad|amv|gmv|mmd|ytpmv)(?![a-zA-Z])|音\s*mad|鬼畜调教|鬼畜|手书|高燃混剪|踩点混剪|踩点|卡点|混剪|'
    r'cg混剪|游戏cg|集锦|燃向|静止系|误解向|二创', re.I)
# 强类型词：MAD/AMV/GMV/MMD/手书/音MAD/鬼畜调教（默认即音乐向剪辑，除非前面已被说话类拦掉）
_TYPE_WORD_RX = re.compile(
    r'(?<![a-zA-Z])(mad|amv|gmv|mmd|ytpmv)(?![a-zA-Z])|音\s*mad|鬼畜调教|手书', re.I)
# 音乐主导的节奏/混音编辑信号 → music_rhythm_edit
_RHYTHM_EDIT_RX = re.compile(
    r'(音\s*mad|鬼畜调教|鬼畜|ytpmv|混音|mashup|踩点|卡点|节奏向|电音混剪|重混|调教)', re.I)

_VIDEO_EXTRA_REJECT = re.compile(r'(建模|模型配布|模型展示|动作配布|镜头配布|改模|骨骼绑定|蒙皮|权重绘制|渲染测试|制作过程|制作流程|工程文件|源码|插件分享)', re.I)

# 歌曲类合集/音乐类合集以外的“音乐区”标题（用于识别非听歌内容之外的纯音乐）
_VOCAL_WORD_RX = re.compile(r'(翻唱|歌曲|人声|唱|演唱|原唱|歌姬|vocaloid|术曲|单曲|原创曲|填词)', re.I)


def _tags_of(it):
    raw = it.get('tag')
    if raw is None:
        raw = it.get('tags')
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x or '').strip()]
    return [x.strip() for x in re.split(r'[,，、;；]+', str(raw or '')) if x.strip()]


def _clean_title_for_reject(title):
    # 《歌名》/「歌名」里的字是歌曲本名，不参与杂谈/教程等关键词扫描
    return re.sub(r'《[^》]*》|「[^」]*」', ' ', str(title or ''))


def _title_music_weight(title):
    w = 0
    for rx, wt in md.TITLE_MUSIC_RX:
        if rx.search(title or ''):
            w += wt
    return w


def _tag_music_weight(tags):
    tag_set = set(t.lower() for t in tags)
    gain = 0
    for keys, w in md.TAG_WEIGHTS:
        for k in keys:
            kk = k.strip().lower()
            if kk in tag_set or (len(kk) >= 2 and any(kk in tg for tg in tag_set if len(tg) <= 18)):
                gain += w
                break
    return gain


def _has_lyrics_evidence(it):
    """在线歌词/听歌识曲证据（生产侧可由 lyrics 缓存 / song_id 结果映射到这些字段）。"""
    if it.get('lyrics_ok') is True or it.get('lyric_ok') is True:
        lines = it.get('lyric_lines') if it.get('lyric_lines') is not None else it.get('lyrics_lines')
        if isinstance(lines, (list, tuple)):
            return len(lines) >= 3
        if isinstance(lines, (int, float)):
            return lines >= 3
        return True
    sid = it.get('song_id') if isinstance(it.get('song_id'), dict) else None
    if it.get('song_id_matched') is True or it.get('songid_matched') is True:
        return True
    if sid and (sid.get('matched') is True or sid.get('title')):
        return True
    if it.get('online_lyrics_matched') is True:
        return True
    return False


def _has_hardsub_flag(it):
    for k in ('hard_subs', 'hard_subs_confirmed', 'has_hardsub_hi', 'hardsub', 'has_hardsub'):
        if it.get(k) is True:
            return True
    return False


def _behavior_of(it):
    """用户行为信号：只做记录/置信度，不参与把内容“洗白”。"""
    plays = 0
    for k in ('plays', 'play_count', 'play_cnt'):
        try:
            plays = max(plays, int(it.get(k) or 0))
        except Exception:
            pass
    comp = it.get('completed_ratio') if it.get('completed_ratio') is not None else it.get('completion')
    try:
        comp = float(comp) if comp is not None else None
    except Exception:
        comp = None
    return {
        'plays': plays, 'completed_ratio': comp,
        'liked': bool(it.get('liked') or it.get('in_liked') or it.get('like')),
        'fav': bool(it.get('fav') or it.get('favorite') or it.get('in_favorite')),
    }


# ---------------------------------------------------------------------------
# 内容分类（与用户偏好无关）：先音频维度，再画面维度
# ---------------------------------------------------------------------------
def _visual_of(ctx, audio_kind):
    """独立评估画面维度，返回 (visual_kind, visual_subtype, reasons)。"""
    text = ctx['title_clean'] + ' ' + ctx['tag_text'] + ' ' + ctx['tname']
    tid, tname = ctx['tid'], ctx['tname']
    reasons = []

    dance_hit = _DANCE_RX.search(text)
    mmd_hit = (tid == 25) or tname in ('MMD·3D', 'MMD') or bool(re.search(r'(?<![a-zA-Z])mmd(?![a-zA-Z])', text, re.I))
    strong_montage_type = re.search(r'(?<![a-zA-Z])(mad|amv|gmv|ytpmv)(?![a-zA-Z])|音\s*mad|鬼畜|手书', text, re.I)
    montage_sig = bool(_VISUAL_MONTAGE_RX.search(text)) or (tid in (22, 24, 25, 47, 121, 183)) \
        or tname in ('GMV', 'MAD·AMV', 'MMD·3D', '同人·手书', '影视混剪', '鬼畜调教', 'MAD', 'MMD')
    live_sig = bool(_LIVE_RX.search(text)) or tname == '音乐现场'
    mv_sig = bool(_MV_HINT_STRONG_RX.search(text)) or tname == 'MV'
    static_sig = bool(_STATIC_LYRIC_RX.search(text))
    subbed = bool(_SUBBED_RX.search(text))

    # 1) 说话/教程类实拍：音频已是说话类时，若标题/标签没有明确蒙太奇词（混剪/MAD/鬼畜…），画面按人物谈话/录屏判定
    if audio_kind in ('podcast_talk', 'tutorial_asmr'):
        m_vis = _VISUAL_MONTAGE_RX.search(ctx['title_clean'] + ' ' + ctx['tag_text']) \
            or _GHOST_WORD_RX.search(ctx['title_clean'] + ' ' + ctx['tag_text'])
        if not m_vis:
            if audio_kind == 'tutorial_asmr':
                return ('talk_capture', 'tutorial', ['画面=教程/实拍/录屏'])
            return ('talk_capture', 'talk', ['画面=人物谈话/口播/实拍'])

    # 1.5) 舞蹈/翻跳/MMD 舞蹈（纯 MAD/AMV/GMV/手书 类型词优先算 montage）
    if dance_hit and (not strong_montage_type or mmd_hit):
        return ('dance_performance', 'mmd_dance' if mmd_hit else 'dance',
                ['画面=舞蹈/翻跳/舞台（%s）' % dance_hit.group(0)])

    # 2) 蒙太奇类画面：MAD/AMV/GMV/MMD/手书/混剪/鬼畜
    if montage_sig:
        if tid == 22 or _GHOST_WORD_RX.search(text) or '鬼畜' in text:
            sub = 'ghost_edit'
        elif mmd_hit:
            sub = 'mmd'
        elif '手书' in text or tid == 47:
            sub = 'handbook'
        elif tid == 121 or re.search(r'(?<![a-zA-Z])gmv(?![a-zA-Z])', text, re.I):
            sub = 'gmv'
        elif re.search(r'(?<![a-zA-Z])(mad|amv)(?![a-zA-Z])|静止系', text, re.I) or tid == 24:
            sub = 'mad_amv'
        else:
            sub = 'mixcut'
        m = _VISUAL_MONTAGE_RX.search(text)
        reasons.append('画面=炫酷混剪/MAD 类（%s）' % (m.group(0) if m else '分区'))
        return ('montage', sub, reasons)

    # 3) Live/现场/演唱会
    if live_sig:
        return ('mv_live', 'live', ['画面=Live/现场/舞台（%s）' % _LIVE_RX.search(text).group(0)])

    # 4) 明确 MV/PV 词
    if _MV_HINT_STRONG_RX.search(text):
        return ('mv_live', 'official_mv_pv', ['画面=MV/PV 信号（%s）' % _MV_HINT_STRONG_RX.search(text).group(0)])

    # 5) 明确静态歌词/专辑图/纯音频
    if static_sig:
        m = _STATIC_LYRIC_RX.search(text)
        return ('static_lyric', 'lyric_or_audio_static', ['画面=静态歌词/专辑图/纯音频（%s）' % m.group(0)])

    # 6) MV 分区（tid=193 / tname=MV）默认按 MV 画面
    if tid == 193 or tname == 'MV':
        return ('mv_live', 'mv_zone', ['画面=MV 分区'])

    # 7) 说话/教程类实拍（音频已是说话类时，优先按人物谈话/录屏画面判定）
    if audio_kind == 'tutorial_asmr':
        return ('talk_capture', 'tutorial', ['画面=教程/实拍/录屏'])
    if audio_kind == 'podcast_talk':
        return ('talk_capture', 'talk', ['画面=人物谈话/口播/实拍'])

    # 8) 串烧/合集/歌单：无 MV 信号时一般是静态/歌单画面
    if ctx['medley']:
        return ('static_lyric', 'medley_audio', ['画面=串烧/合集（通常为静态/歌单画面）'])

    # 9) 带字幕/中字的音乐视频（常见于翻唱/演唱剪辑，非“歌词版”时按 MV/Live 类）
    if subbed and audio_kind in MUSIC_AUDIO_KINDS:
        return ('mv_live', 'subbed_mv', ['画面=带字幕的音乐视频（%s）' % _SUBBED_RX.search(text).group(0)])

    return ('unknown', '', ['无明确画面线索'])


def _audio_evidence_level(ctx):
    """音频“是音乐”的证据强度：'strong' / 'medium' / 'weak' / ''（无）。"""
    if ctx['strong_song_strict'] or ctx['book_song'] or ctx['song_title_hit'] or ctx['lyrics_ev']:
        return 'strong'
    if ctx['tag_w'] >= 18 and ctx['song_word']:
        return 'strong'
    if ctx['mv_sig'] or ctx['instrumental_sig']:
        return 'medium'
    if ctx['tag_w'] > 0 or ctx['title_w_main'] > 0:
        return 'medium'
    if ctx['song_word'] or ctx['explicit_music_words']:
        return 'medium'
    return ''


def _montage_audio_kind(text):
    if _RHYTHM_EDIT_RX.search(text):
        return 'music_rhythm_edit'
    if _INSTRUMENTAL_RX.search(text) and not _VOCAL_WORD_RX.search(text):
        return 'music_instrumental'
    return 'music_vocal'


def classify(it):
    """按内容信号输出双维度分类：
    {'audio_kind','audio_subtype','visual_kind','visual_subtype',
     'category','subtype'(兼容旧字段), 'confidence','reasons','signals'}
    """
    _ensure_md()
    if not isinstance(it, dict):
        return {'audio_kind': 'unknown', 'audio_subtype': 'invalid',
                'visual_kind': 'unknown', 'visual_subtype': '',
                'category': 'unknown', 'subtype': 'invalid', 'confidence': 0.0,
                'reasons': ['非字典条目'], 'signals': {}}
    tid = 0
    try:
        tid = int(it.get('tid') or it.get('typeid') or 0)
    except Exception:
        tid = 0
    tname = str(it.get('tname') or it.get('typename') or '').strip()
    tname_v2 = str(it.get('tname_v2') or '')
    title = str(it.get('title') or '').strip()
    desc = str(it.get('desc') or it.get('description') or '')[:200]
    tags = _tags_of(it)
    tag_text = ' '.join(tags)
    dur = md.parse_sec(it.get('duration') if it.get('duration') is not None else it.get('dur'))
    title_clean = _clean_title_for_reject(title)
    title_tags = title_clean + ' ' + tag_text
    behavior = _behavior_of(it)
    lyrics_ev = _has_lyrics_evidence(it)
    hard_sub = _has_hardsub_flag(it)
    reasons = []

    page = 0
    for pk in ('page', 'pages', 'videos'):
        try:
            if it.get(pk) is not None:
                page = max(page, int(it.get(pk) or 0))
        except Exception:
            pass
    is_multi = bool(page > 1 or it.get('multi_p') is True)

    # ---------------- 基础信号 ----------------
    title_w = _title_music_weight(title)
    # 去掉裸 MAD/AMV/MMD/GMV 类型词后的标题音乐权重（避免“带个 MAD 字样”就算强歌曲证据）
    title_no_montage = re.sub(r'(?i)(?<![a-zA-Z])(gmv|amv|mad|mmd)(?![a-zA-Z])', ' ', title)
    title_w_main = _title_music_weight(title_no_montage)
    tag_w = _tag_music_weight(tags)
    song_word = bool(_SONG_WORD_RX.search(title + ' ' + tag_text))
    book_name = bool(re.search(r'《[^《》\n]{1,40}》', title))
    quote_title = bool(re.search(r'[「『][^」』\n]{1,40}[」』]', title))
    song_context = bool(_SONG_CONTEXT_RX.search(title + ' ' + tag_text))
    book_song = bool(book_name and song_context)
    song_title_hit = bool(_SONG_TITLE_RX.search(title + ' ' + tag_text))
    # “纯音乐”类信号：注意排除“翻唱/歌曲/人声/唱”等有声信号
    instrumental_sig = bool(_INSTRUMENTAL_RX.search(title + ' ' + tag_text)) and not _VOCAL_WORD_RX.search(title + ' ' + tag_text)
    accomp_only = bool(_ACCOMP_ONLY_RX.search(title_clean + ' ' + tag_text))
    mv_sig = bool(_MV_HINT_STRONG_RX.search(title + ' ' + tag_text))
    # 去空白后的标题：兼容 “蒸 氣 波 合 輯” 这类加空格排版的合集标题
    title_compact = re.sub(r'\s+', '', title)
    medley_hit = bool(_MEDLEY_RX.search(title + ' ' + title_compact + ' ' + tag_text)) or bool(md.MIX_COLLECTION_RX.search(title))
    medley_core = bool(re.search(r'串烧|组曲|medley|连唱|nonstop', title + ' ' + tag_text, re.I))
    medley_songish = bool(_MEDLEY_SONG_RX.search(title + ' ' + title_compact + ' ' + tag_text))
    ghost_zone = (tid in _GHOST_TIDS) or ('鬼畜' in tname) or ('音MAD' in tname) or ('音mad' in tname)
    ghost_word = bool(_GHOST_WORD_RX.search(title + ' ' + tag_text)) or ghost_zone
    gmv_zone = (tid in _GMV_TIDS) or tname == 'GMV' or bool(re.search(r'(?<![a-zA-Z])gmv(?![a-zA-Z])|游戏gmv', title + ' ' + tag_text, re.I))
    amv_zone = (tid in _AMV_MMD_ZONE_TIDS) or tname in ('MMD·3D', 'MMD', 'MAD·AMV', 'MAD', '同人·手书')
    mixcut_zone = (tid in _MIXCUT_ZONE_TIDS) or tname in ('动画综合', '影视混剪')
    core_zone = (tid in set(md.CORE_MUSIC_TIDS)) or tname_v2.startswith('音乐') or '/音乐' in tname_v2 \
        or tname in _MUSIC_TNAMES
    soft_zone = (tid in _SOFT_MUSIC_TIDS) or tname in _SOFT_MUSIC_TNAMES
    # 电台/音乐教学属于 soft_zone，不算“纯音乐核心区”
    if tid == 193 or tname == 'MV':
        core_zone = True
    no_zone_meta = (not tid) and (not tname) and (not tname_v2)
    type_word = bool(_TYPE_WORD_RX.search(title + ' ' + tag_text)) or ghost_zone
    montage_word = type_word or bool(_VISUAL_MONTAGE_RX.search(title + ' ' + tag_text))

    strong_song_strict = bool(
        (title_w_main >= 14) or book_song or song_title_hit or (tag_w >= 18 and song_word) or
        (lyrics_ev and (song_word or book_name or title_w_main >= 10))
    )
    strong_song = bool(strong_song_strict or (title_w >= 14))
    strong_music_zone = core_zone and not soft_zone
    explicit_music_words = bool(re.search(r'音乐|歌曲|歌|曲|bgm|翻唱|配乐|混音|remix|mv|pv|mad|amv|mmd|gmv|手书', title + ' ' + tag_text, re.I))
    music_ev_level = _audio_evidence_level({
        'strong_song_strict': strong_song_strict, 'book_song': book_song, 'song_title_hit': song_title_hit,
        'lyrics_ev': lyrics_ev, 'tag_w': tag_w, 'song_word': song_word, 'mv_sig': mv_sig,
        'instrumental_sig': instrumental_sig, 'title_w_main': title_w_main, 'explicit_music_words': explicit_music_words,
    })

    base_signals = {
        'tid': tid, 'tname': tname, 'tname_v2': tname_v2, 'duration': dur, 'page': page, 'is_multi': is_multi,
        'title_music_weight': title_w, 'title_music_weight_main': title_w_main,
        'tag_music_weight': tag_w, 'song_word': song_word, 'book_name': book_name, 'quote_title': quote_title,
        'instrumental': instrumental_sig, 'accomp_only': accomp_only, 'mv_signal': mv_sig, 'medley': medley_hit,
        'core_music_zone': core_zone, 'soft_music_zone': soft_zone, 'no_zone_meta': no_zone_meta,
        'strong_song_signal': strong_song_strict, 'lyrics_or_songid_evidence': lyrics_ev,
        'hardsub_flag': hard_sub, 'music_evidence': music_ev_level,
        'montage_word': montage_word, 'type_word': type_word, 'ghost_zone': ghost_zone,
        'ghost_word': ghost_word, 'gmv_zone': gmv_zone, 'amv_zone': amv_zone, 'mixcut_zone': mixcut_zone,
        'range_ok': bool(35 <= dur <= 14400) if dur > 0 else True,
        'behavior': behavior,
    }

    def _out(audio_kind, audio_sub, conf, extra_reasons, visual=None):
        rs = list(extra_reasons or [])
        if visual is None:
            visual = _visual_of(ctx, audio_kind)
        vk, vs, vrs = visual
        is_medley = bool(medley_hit and (
            audio_sub in ('medley', 'long_mix', 'over_limit_mix', 'ext_medley', 'medley_audio') or
            (audio_kind in MUSIC_AUDIO_KINDS and medley_hit and dur >= 420)
        ))
        # 兼容旧 category
        if audio_kind == 'unknown':
            cat = 'unknown'
        elif audio_kind == 'podcast_talk':
            cat = 'podcast_radio' if ctx_podcast else 'talk_other'
        elif audio_kind == 'tutorial_asmr':
            cat = 'talk_other'
        elif audio_kind == 'music_instrumental':
            cat = 'medley_mix' if is_medley else 'instrumental'
        elif audio_kind == 'music_vocal':
            if is_medley:
                cat = 'medley_mix'
            elif vk in ('mv_live', 'montage', 'dance_performance'):
                cat = 'mv'
            else:
                cat = 'music_song'
        else:  # music_rhythm_edit
            cat = 'medley_mix' if is_medley else 'mv'
        sig = dict(base_signals)
        sig['reasons_all'] = rs + vrs
        sig['is_medley'] = is_medley
        return {
            'audio_kind': audio_kind, 'audio_subtype': audio_sub,
            'visual_kind': vk, 'visual_subtype': vs,
            'category': cat, 'subtype': audio_sub,
            'confidence': round(float(conf), 2), 'reasons': rs + vrs, 'signals': sig,
        }

    # 上下文（供画面维度使用）
    ctx = {
        'tid': tid, 'tname': tname, 'title_clean': title_clean, 'tag_text': tag_text,
        'medley': medley_hit, 'title': title,
    }
    ctx_podcast = False

    # 0) 明显无效
    if it.get('valid') is False or (title and title in ('已失效视频', '已删除')):
        return _out('unknown', 'invalid', 0.9, ['条目已失效'])

    # 1) 教程 / 建模制作展示 / ASMR / 助眠 / 白噪音 → tutorial_asmr（一票否决）
    #    只扫标题/标签/分区，不扫简介（简介里常见“视频教程：链接”，会把正常歌曲误杀）
    hard_text = title_clean + ' ' + tag_text + (' ' + tname if tname not in _SOFT_MUSIC_TNAMES else '')
    hard_hit = md.HARD_REJECT_RX.search(hard_text) or _VIDEO_EXTRA_REJECT.search(hard_text)
    if hard_hit:
        kw = hard_hit.group(0)
        # 二创区（MAD/AMV/MMD/GMV）里的“渲染测试”多是带歌的舞蹈/剪辑；模型配布/建模等词在正则里更靠前会优先命中
        if kw == '渲染测试' and ((tid in _AMV_MMD_ZONE_TIDS or tid in _GMV_TIDS)
                               or tname in ('MMD·3D', 'MMD', 'MAD·AMV', 'GMV')):
            pass
        else:
            return _out('tutorial_asmr', 'tutorial_or_asmr', 0.95, ['音频=教程/制作展示/ASMR 一票否决（%s）' % kw])

    # 2) 播客 / 电台 / 有声书 / 有声小说 / 曲艺 / 访谈 / 朗读（强词：标题/标签；简介仅在无歌曲证据时作数）
    pod_hit = _PODCAST_STRONG_RX.search(title_clean + ' ' + tag_text)
    pod_desc = None
    if not strong_song and not medley_hit and not (strong_music_zone and not soft_zone):
        pod_desc = re.search(r'(播客|podcast|有声书|有声小说|听书(?!人)|广播剧|相声|评书)', desc, re.I)
    if pod_hit or pod_desc:
        kw = (pod_hit.group(0) if pod_hit else pod_desc.group(0))
        ctx_podcast = True
        return _out('podcast_talk', 'podcast', 0.92, ['音频=说话类强信号（%s）' % kw])

    # 3) 杂谈/攻略/实况/教程/新闻/解说/纪录片/台词配音 等（一票否决级，串烧/情歌剧情版等豁免）
    talk_m = _TALK_KILL_RX.search(title_clean + ' ' + tag_text) or _EXTRA_REJECT_RX.search(title_clean + ' ' + tag_text)
    if talk_m:
        kw = talk_m.group(0)
        exempt = False
        if kw in ('盘点', '排行榜') and medley_hit:
            exempt = True  # “年度热歌排行榜串烧”这类歌曲合集豁免
        elif kw in ('剧情向', '剧情') and (mv_sig or (strong_song_strict and strong_music_zone)):
            exempt = True  # 《歌名》剧情版 MV
        elif kw in ('整活', '搞笑整活') and (gmv_zone or ghost_zone or amv_zone or type_word):
            exempt = True  # 鬼畜/GMV/MAD 等音乐主导二创里的“整活/鬼畜”字样不算说话类
        elif kw == '网盘转载' and strong_music_zone:
            exempt = True  # 音乐核心区的搬运/转载仍是歌曲
        if not exempt:
            return _out('podcast_talk', 'talk_or_tutorial', 0.9, ['音频=杂谈/实况/台词等非音乐（%s）' % kw])

    # 4) 鬼畜调教 / 音MAD（音频主体是音乐/节奏混音）→ music_rhythm_edit
    if ghost_zone or ghost_word:
        ghost_music_ev = bool(_GHOST_MUSIC_RX.search(title_clean + ' ' + tag_text)) or strong_song_strict \
            or lyrics_ev or song_word or (strong_music_zone and not soft_zone)
        if ghost_zone or ghost_music_ev:
            sub = 'ghost_edit' if not re.search(r'音\s*mad|ytpmv', title + ' ' + tag_text, re.I) else 'yinmad'
            conf = 0.8 if ghost_music_ev else 0.68
            return _out('music_rhythm_edit', sub, conf,
                        ['音频=音乐主导的鬼畜调教/音MAD（%s）' % ('音乐/歌曲证据' if ghost_music_ev else '鬼畜区默认音乐向')])
        return _out('unknown', 'ghost_unsure', 0.42, ['音频=疑似鬼畜但缺少音乐证据（待定，不自动播）'])

    # 5) GMV：游戏音乐视频，默认音频是音乐（踩点/混音 → rhythm_edit）
    if gmv_zone:
        ak = _montage_audio_kind(title_clean + ' ' + tag_text)
        conf = 0.76 if music_ev_level in ('strong', 'medium') else 0.64
        return _out(ak, 'gmv', conf, ['音频=GMV 游戏音乐视频（默认音乐主导，%s）' % (AUDIO_LABELS[ak])])

    # 6) MAD / AMV / MMD / 手书 二创区：默认音频是音乐（除非前面的说话/教程已拦掉）
    if amv_zone:
        ak = _montage_audio_kind(title_clean + ' ' + tag_text)
        if tid == 25 or tname in ('MMD·3D', 'MMD'):
            sub = 'mmd'
        elif tid == 47 or tname == '同人·手书' or '手书' in title_tags:
            sub = 'handbook'
        else:
            sub = 'mad_amv'
        conf = 0.8 if music_ev_level in ('strong', 'medium') else 0.66
        return _out(ak, sub, conf, ['音频=二创区（MAD/AMV/MMD/手书）默认音乐主导（%s）' % AUDIO_LABELS[ak]])

    # 7) 标题/标签里的强二创类型词（MAD/AMV/GMV/MMD/手书/音MAD/鬼畜调教/带音乐证据的混剪踩点）
    mixcut_music_ev = bool(
        song_word or strong_song_strict or mv_sig or instrumental_sig or lyrics_ev or book_song or song_title_hit
        or re.search(r'(高燃|燃向|燃|踩点|卡点|bgm|背景音乐|音乐|歌|神曲|战歌|燃曲|混音|音mad|电音)', title + ' ' + tag_text, re.I)
        or tag_w >= 18
    )
    if type_word:
        ak = _montage_audio_kind(title_clean + ' ' + tag_text)
        m = _TYPE_WORD_RX.search(title + ' ' + tag_text)
        sub = 'mad_amv' if re.search(r'mad|amv', m.group(0), re.I) else (
            'gmv' if re.search(r'gmv', m.group(0), re.I) else (
                'mmd' if re.search(r'mmd', m.group(0), re.I) else 'montage'))
        conf = 0.78 if mixcut_music_ev else 0.64
        return _out(ak, sub, conf, ['音频=二创类型词（%s）默认音乐主导' % m.group(0)])
    if montage_word and mixcut_music_ev and not mixcut_zone:
        ak = _montage_audio_kind(title_clean + ' ' + tag_text)
        return _out(ak, 'mixcut', 0.68, ['音频=混剪/踩点且带音乐证据（%s）' % AUDIO_LABELS[ak]])

    # 8) 弱电台信号（title/tag 含 电台|radio|fm，或分区=电台）：长音频或带集数标记且无歌曲证据才算说话类
    weak_radio = bool(_RADIO_WEAK_RX.search(title + ' ' + tag_text)) or tname == '电台'
    episode_hit = bool(_EPISODE_RX.search(title_clean))
    if weak_radio and not strong_song and not strong_music_zone and not (medley_hit and medley_songish):
        if dur >= 600 or episode_hit:
            ctx_podcast = True
            return _out('podcast_talk', 'radio', 0.8,
                        ['音频=电台*集数信号且无歌曲证据（分区=%s 时长=%ss）' % (tname or '-', int(dur))])
    if episode_hit and not strong_song and not medley_hit and not soft_zone and dur >= 900:
        ctx_podcast = True
        return _out('podcast_talk', 'episode_long', 0.72, ['音频=第 N 期/集 + 超长音频且无歌曲证据'])

    # 9) 标题/标签里的软性杂词（盘点/排行榜/TOP/剧情/游戏/搞笑/整活…）：串烧/强歌曲信号可豁免
    soft = _SOFT_TALK_RX.search(title_clean + ' ' + tag_text)
    if soft and not (medley_hit and medley_songish) and not strong_song and not strong_music_zone and not (amv_zone or mixcut_zone):
        return _out('podcast_talk', 'soft_talk', 0.72, ['音频=软性非听歌词（%s）且无歌曲证据' % soft.group(0)])

    # 10) 动画综合 / 影视混剪：画面是混剪，但音频需音乐证据（否则待定/台词向已在前拦截）
    if mixcut_zone:
        if mixcut_music_ev or montage_word:
            ak = _montage_audio_kind(title_clean + ' ' + tag_text)
            if ak == 'music_vocal' and not re.search(r'(高燃|燃向|踩点|卡点|混音|音mad|鬼畜|节奏|bgm|背景音乐|燃)', title + ' ' + tag_text, re.I)\
                    and not song_word and not strong_song_strict and not mv_sig and not instrumental_sig:
                ak = 'music_rhythm_edit'
            return _out(ak, 'mixcut', 0.72, ['音频=动画/影视混剪且带音乐证据（%s）' % AUDIO_LABELS[ak]])
        return _out('unknown', 'mixcut_unsure', 0.45, ['音频=动画/影视混剪区且无音乐证据，待定'])

    # 11) 串烧 / 长音乐合集
    medley_core_ok = bool(re.search(r'串烧|组曲|medley|连唱|nonstop', title + ' ' + tag_text, re.I))
    medley_songish2 = medley_songish or strong_music_zone or strong_song_strict or instrumental_sig
    if medley_hit and medley_songish2 and (dur >= 420 or (medley_core_ok and dur >= 60)):
        sub = 'medley' if medley_core_ok else 'long_mix'
        ak = 'music_instrumental' if instrumental_sig else 'music_vocal'
        return _out(ak, sub, 0.8, ['音频=多首/长音乐合集（时长 %ss）' % int(dur)])

    # 12) 核心音乐区（不含 电台/音乐教学 软区）
    if strong_music_zone:
        if tid == 193 or tname == 'MV' or mv_sig:
            return _out('music_vocal', 'official_mv', 0.85, ['音频=音乐区 MV/PV（人声/歌曲向）'])
        if accomp_only:
            return _out('music_instrumental', 'accomp', 0.8, ['音频=纯伴奏/无人声伴奏'])
        if instrumental_sig:
            return _out('music_instrumental', 'instrumental', 0.82, ['音频=音乐区纯音乐/演奏信号'])
        if dur > 14400:
            return _out('music_vocal', 'over_limit_mix', 0.6, ['音频=音乐区超长合集（超默认时长上限）'])
        if dur and dur < 35:
            return _out('unknown', 'too_short', 0.7, ['时长不足 35 秒'])
        return _out('music_vocal', 'song', 0.9, ['音频=核心音乐分区（tid=%s tname=%s）' % (tid, tname or '-')])

    # 13) 软音乐区：电台(267) / 音乐教学(244) —— 可能是歌，可能是节目/课
    if soft_zone:
        if dur and dur > 900 and not medley_hit:
            if tname == '电台' or weak_radio:
                ctx_podcast = True
                return _out('podcast_talk', 'radio_long', 0.75, ['音频=电台/音乐教学区超长音频且无歌曲证据'])
            return _out('unknown', 'soft_zone_long', 0.45, ['音频=软音乐区超长音频且无串烧/歌曲证据'])
        if dur and dur < 35:
            return _out('unknown', 'too_short', 0.7, ['时长不足 35 秒'])
        if accomp_only:
            return _out('music_instrumental', 'accomp', 0.78, ['音频=纯伴奏/无人声伴奏'])
        if instrumental_sig:
            return _out('music_instrumental', 'instrumental', 0.72, ['音频=软音乐区纯音乐信号'])
        if mv_sig and strong_song_strict:
            return _out('music_vocal', 'official_mv', 0.72, ['音频=软音乐区 MV 信号'])
        if strong_song_strict or song_word or book_song or lyrics_ev:
            return _out('music_vocal', 'zone_song', 0.72, ['音频=软音乐区（%s）且带歌曲证据、无说话类强信号' % (tname or tid)])
        # 短音频但完全没有歌曲证据：保守判待定（避免 5 分钟电台节目被当歌自动播）
        return _out('unknown', 'soft_zone_unsure', 0.4, ['音频=软音乐区但无歌曲证据'])

    # 14) 完全没有分区/标签元数据（自建歌单、K 歌歌单旧条目、仅标题快照）：仅凭标题音乐词放宽
    if no_zone_meta:
        if montage_word and (song_word or _TITLE_ONLY_MUSIC_RX.search(title + ' ' + tag_text) or strong_song_strict):
            ak = _montage_audio_kind(title_clean + ' ' + tag_text)
            if dur and dur < 35:
                return _out('unknown', 'too_short', 0.7, ['时长不足 35 秒'])
            return _out(ak, 'title_montage', 0.66, ['音频=无分区元数据但标题带二创+音乐词'])
        if mv_sig and _TITLE_ONLY_MUSIC_RX.search(title + ' ' + tag_text):
            if dur and dur < 35:
                return _out('unknown', 'too_short', 0.7, ['时长不足 35 秒'])
            return _out('music_vocal', 'official_mv', 0.6, ['音频=无分区元数据但标题带 MV/PV 信号'])
        if instrumental_sig:
            if dur and dur < 35:
                return _out('unknown', 'too_short', 0.7, ['时长不足 35 秒'])
            return _out('music_instrumental', 'instrumental', 0.58, ['音频=无分区元数据但标题带纯音乐信号'])
        if _TITLE_ONLY_MUSIC_RX.search(title + ' ' + tag_text):
            if dur and dur < 35:
                return _out('unknown', 'too_short', 0.7, ['时长不足 35 秒'])
            return _out('music_vocal', 'title_only', 0.58, ['音频=无分区元数据但标题带音乐词'])
        if dur and dur < 35:
            return _out('unknown', 'too_short', 0.7, ['时长不足 35 秒'])
        return _out('unknown', 'no_evidence', 0.3, ['缺少歌曲/说话类明确证据'])

    # 15) 其他分区：调用 music_detect.score_music 做旧口径补充 + 本分类器强信号
    mres = md.score_music({'tid': tid, 'tname': tname, 'tname_v2': tname_v2, 'title': title,
                           'tag': tag_text, 'desc': desc, 'duration': dur})
    if mres.get('is_music'):
        kind = str(mres.get('kind') or '')
        if kind == 'GMV':
            ak = _montage_audio_kind(title_clean + ' ' + tag_text)
            return _out(ak, 'ext_gmv', 0.72, ['旧规则判定为拓展音乐（GMV，音乐主导）'])
        if kind in ('MMD', 'AMV', '手书', 'MAD'):
            ak = _montage_audio_kind(title_clean + ' ' + tag_text)
            return _out(ak, 'ext_' + kind.lower(), 0.7, ['旧规则拓展音乐（%s）' % kind])
        if accomp_only:
            return _out('music_instrumental', 'accomp', 0.75, ['纯伴奏/无人声伴奏'])
        if instrumental_sig:
            return _out('music_instrumental', 'instrumental', 0.7, ['旧规则拓展音乐且纯音乐信号'])
        if dur and dur < 35:
            return _out('unknown', 'too_short', 0.7, ['时长不足 35 秒'])
        return _out('music_vocal', 'ext_song', 0.7, ['旧规则拓展音乐（kind=%s）' % (kind or tname or '-')])

    # 16) 强歌曲标题/标签（跨分区翻唱、纯享、带歌名的歌曲等）
    step_hit = song_title_hit or bool(re.search(
        r'翻唱|cover|主题曲|片头曲|片尾曲|插曲|原创曲|单曲|歌曲|演唱|之歌|金曲|神曲|《.+》|『.+』', title + ' ' + tag_text, re.I))
    if strong_song_strict and (title_w_main >= 14 or book_song or song_title_hit) and step_hit:
        if dur and dur < 35:
            return _out('unknown', 'too_short', 0.7, ['时长不足 35 秒'])
        if dur and dur > 900 and not medley_hit:
            if song_word or instrumental_sig:
                return _out('music_vocal', 'long_mix', 0.55, ['跨分区超长歌曲类视频，按长合集处理'])
            return _out('unknown', 'ext_long_unsure', 0.55, ['跨分区超长歌曲类视频且证据不足'])
        if mv_sig:
            return _out('music_vocal', 'official_mv', 0.62, ['跨分区 MV/PV 强标题信号'])
        return _out('music_vocal', 'ext_song', 0.62, ['跨分区歌曲强标题信号'])

    # 17) 歌词/识曲证据（独立于播放行为的“内容证据”）：可把无硬伤的视频判为歌曲
    if lyrics_ev and (not dur or 35 <= dur <= 900):
        return _out('music_vocal', 'lyrics_evidence', 0.65, ['音频=在线歌词/听歌识曲命中证据'])

    # 旧规则 likely 但仍证据不足：保持 unknown（不因“疑似”进自动队列）
    if mres.get('is_likely'):
        return _out('unknown', 'likely_unsure', 0.4, ['旧规则仅判为疑似（score=%s），待定' % mres.get('score')])

    if medley_hit and dur >= 420 and medley_songish:
        return _out('music_vocal', 'ext_medley', 0.6, ['跨分区合集且带歌曲类词'])

    if dur and dur < 35:
        return _out('unknown', 'too_short', 0.7, ['时长不足 35 秒'])

    return _out('unknown', 'no_evidence', 0.3, ['缺少歌曲/说话类明确证据'])


# ---------------------------------------------------------------------------
# 偏好决策（最后一道 gate）
# ---------------------------------------------------------------------------
def _match_upper(name, uppers):
    nu = _norm_upper(name)
    if not nu:
        return False
    for u in (uppers or []):
        if nu == _norm_upper(u):
            return True
        # 支持 “UP主名 (mid=123)” 这种带 mid 的写法
        m = re.search(r'\(mid\s*[=:]\s*(\d+)\)', str(u))
        if m and nu == _norm_upper(re.sub(r'\(mid[^)]*\)', '', str(u))):
            return True
    return False


def _match_keywords(text, keywords):
    t = str(text or '').lower()
    for k in (keywords or []):
        kk = str(k or '').strip().lower()
        if kk and kk in t:
            return kk
    return ''


def _folders_of(it):
    out = []
    for k in ('folder_names', 'folders'):
        v = it.get(k)
        if isinstance(v, (list, tuple)):
            out.extend(str(x or '') for x in v)
    for k in ('folder_name', 'folder'):
        v = it.get(k)
        if v:
            out.append(str(v))
    return [x for x in out if x]


def resolve_scene(scene=None, entry=None, prefs=None):
    """确定评估场景：显式 scene > 显式 entry 映射 > prefs.default_scene。"""
    if scene in SCENES:
        return scene
    if entry:
        e = str(entry).strip().lower()
        if e in ENTRY_SCENES:
            return ENTRY_SCENES[e]
    dflt = 'normal_listen'
    if isinstance(prefs, dict):
        ds = prefs.get('default_scene')
        if ds in SCENES:
            dflt = ds
    return dflt


def _karaoke_lyric_ok(it, sig):
    """KTV 歌词/字幕条件：标题/标签有歌词字幕词，或 lyrics 证据，或 hard_subs 标记。"""
    if sig.get('lyrics_or_songid_evidence'):
        return True, 'lyrics/song_id 证据'
    if sig.get('hardsub_flag'):
        return True, 'hard_subs 标记'
    text = str(it.get('title') or '') + ' ' + ' '.join(_tags_of(it))
    m = re.search(r'(歌词|字幕|lyrics?|中字|中日|中英|双语|卡拉\s*ok|karaoke|ktv)', text, re.I)
    if m:
        return True, '标题/标签：%s' % m.group(0)
    return False, ''


def evaluate(it, prefs=None, entry=None, context='auto', scene=None):
    """最后一道 gate：返回双维度评估结果。

    返回字段：
      audio_kind, audio_subtype, visual_kind, visual_subtype,
      category, subtype（兼容旧字段）, confidence,
      allowed（是否允许进入该场景的后台自动播放/推荐/歌单/预取队列）,
      manual_allowed（用户手动点播/手动加入是否允许，除失效外恒 True）,
      reason, reasons, signals, entry, context, scene
    规则：
      - context='manual'：不拦截（不进自动队列）。
      - 入口总闸：entry 在 prefs['entries'] 且关闭 → 一律不允许。
      - 黑名单 > 白名单 > 场景 gate；KTV 场景下白名单不越过“人声歌曲+歌词/字幕”严格条件。
      - normal_listen / wallpaper_screensaver 按 scenes[scene] 的 audio_kinds + visual_style 判定。
      - 来源纳入（收藏夹/稍后再看/喜欢）仅在 normal_listen 下把 audio unknown 升级为允许。
      - 用户行为（播放次数/完播/收藏）永不改写硬拒绝或 unknown。
    """
    prefs = normalize_prefs(prefs)
    c = classify(it)
    audio, visual = c['audio_kind'], c['visual_kind']
    sig = c['signals']
    reasons = list(c['reasons'])
    manual_allowed = (c['audio_subtype'] != 'invalid')
    scene = resolve_scene(scene, entry, prefs)
    out = {
        'audio_kind': audio, 'audio_subtype': c['audio_subtype'],
        'visual_kind': visual, 'visual_subtype': c['visual_subtype'],
        'category': c['category'], 'subtype': c['subtype'], 'confidence': c['confidence'],
        'scene': scene,
        'allowed': False, 'manual_allowed': manual_allowed, 'reason': '', 'reasons': reasons,
        'signals': sig, 'entry': entry or '', 'context': context or 'auto',
    }
    if context == 'manual':
        out['allowed'] = False
        out['reason'] = '手动点播：不拦截（不进入自动队列）'
        return out
    if not manual_allowed:
        out['reason'] = '条目失效'
        return out
    if not prefs.get('enabled', True):
        out['allowed'] = True
        out['reason'] = '听歌筛选已关闭（用户设置）'
        return out
    if entry and entry in prefs['entries'] and not prefs['entries'][entry]:
        out['reason'] = '入口「%s」已在设置中关闭' % entry
        return out
    # 同一场景下的联动总闸：关闭 wallpaper 同时关闭 screensaver/pmwall 等壁纸入口；关闭 karaoke 同时关闭 ktv/pmkara
    if entry:
        _e = str(entry).strip().lower()
        _sc = ENTRY_SCENES.get(_e)
        if _sc == 'wallpaper_screensaver' and _e != 'wallpaper' and not prefs['entries'].get('wallpaper', True):
            out['reason'] = '入口「wallpaper」已在设置中关闭（壁纸/屏保场景总闸）'
            return out
        if _sc == 'karaoke' and _e != 'karaoke' and not prefs['entries'].get('karaoke', True):
            out['reason'] = '入口「karaoke」已在设置中关闭（KTV 场景总闸）'
            return out

    bv = _norm_bv(it.get('bvid') or it.get('key'))
    upper = str(it.get('upper') or it.get('author') or '')
    title = str(it.get('title') or '')
    text_all = title + ' ' + ' '.join(_tags_of(it))
    folders = _folders_of(it)

    # 合并自定义分类（启用者）
    wl = {k: list(v) for k, v in prefs['whitelist'].items()}
    bl = {k: list(v) for k, v in prefs['blacklist'].items()}
    uc_audio = set()
    uc_visual = set()
    extra_folders = list(prefs['sources'].get('favorite_folders') or [])
    for uc in prefs.get('user_categories') or []:
        if not uc.get('enabled', True):
            continue
        uc_audio |= set(uc.get('enable_audio_kinds') or [])
        uc_visual |= set(uc.get('enable_visual_kinds') or [])
        wl['uppers'] += uc.get('uppers') or []
        wl['keywords'] += uc.get('keywords') or []
        wl['bvids'] += uc.get('bvids') or []
        extra_folders += uc.get('folders') or []

    # 1) 黑名单优先
    if bv and bv in [_norm_bv(x) for x in bl['bvids']]:
        out['reason'] = '黑名单视频'
        return out
    if upper and _match_upper(upper, bl['uppers']):
        out['reason'] = '黑名单 UP：%s' % upper[:24]
        return out
    kb = _match_keywords(text_all, bl['keywords'])
    if kb:
        out['reason'] = '黑名单关键词：%s' % kb
        return out

    # 2) 白名单（显式纳入；KTV 场景不越过严格条件）
    wl_hit = ''
    if bv and bv in [_norm_bv(x) for x in wl['bvids']]:
        wl_hit = '白名单视频'
    elif upper and _match_upper(upper, wl['uppers']):
        wl_hit = '白名单 UP：%s' % upper[:24]
    else:
        kw = _match_keywords(text_all, wl['keywords'])
        if kw:
            wl_hit = '白名单关键词：%s' % kw

    dur = float(sig.get('duration') or 0)
    max_dur = int(prefs['medley'].get('max_duration_sec') or 14400)
    is_medley = bool(sig.get('is_medley'))

    def _medley_block():
        if is_medley and dur and dur > max_dur:
            out['reason'] = '长合集时长 %ss 超过上限 %ss' % (int(dur), max_dur)
            return True
        return False

    # 3) KTV 场景：固定严格（不受 normal/屏保/白名单/类别开关放宽）
    if scene == 'karaoke':
        if audio != 'music_vocal':
            out['reason'] = 'KTV 严格模式：仅允许人声歌曲（当前音频=%s）' % AUDIO_LABELS.get(audio, audio)
            return out
        if sig.get('accomp_only') or sig.get('instrumental') or c['audio_subtype'] in ('accomp', 'instrumental'):
            out['reason'] = 'KTV 严格模式：排除纯音乐/纯伴奏'
            return out
        ok_l, src_l = _karaoke_lyric_ok(it, sig)
        if not ok_l:
            out['reason'] = 'KTV 严格模式：缺少歌词/字幕条件（可加歌词字幕或等待 hard_subs 检测）'
            return out
        if _medley_block():
            return out
        out['allowed'] = True
        out['reason'] = 'KTV 严格模式通过（人声歌曲+%s）%s' % (src_l, ('；' + wl_hit) if wl_hit else '')
        return out

    # 4) normal_listen / wallpaper_screensaver：场景 profile
    prof = prefs['scenes'][scene]
    audio_ok = bool(prof['audio_kinds'].get(audio, False)) or (audio in uc_audio)
    vs = prof['visual_style']
    vis_allow = dict(vs['allow'])
    for vk in uc_visual:
        vis_allow[vk] = True
    if vs.get('mode') == 'any_visual':
        vis_ok = True
    else:
        vis_ok = bool(vis_allow.get(visual, False))
        # 谈话画面随 podcast_talk 音频开关放行（打开播客后才会出现在屏保）
        if not vis_ok and visual == 'talk_capture' and audio == 'podcast_talk' and audio_ok:
            vis_ok = True

    out['visual_ok'] = bool(vis_ok)
    out['audio_ok'] = bool(audio_ok)

    # 白名单：显式用户选择，直接放行（仍受入口总闸/黑名单约束）
    if wl_hit:
        if is_medley and not (prof['audio_kinds'].get(audio) or audio in uc_audio):
            pass
        else:
            out['allowed'] = True
            out['reason'] = wl_hit
            return out

    if audio_ok and vis_ok:
        if _medley_block():
            return out
        out['allowed'] = True
        if scene == 'wallpaper_screensaver':
            out['reason'] = '屏保场景通过：音频=%s，画面=%s' % (
                AUDIO_LABELS.get(audio, audio), VISUAL_LABELS.get(visual, visual))
        else:
            out['reason'] = '场景允许：音频=%s%s' % (
                AUDIO_LABELS.get(audio, audio),
                ('，画面=%s' % VISUAL_LABELS.get(visual, visual)) if vs.get('mode') != 'any_visual' else '')
        return out

    if audio_ok and not vis_ok:
        out['reason'] = '画面风格未开启：%s（%s；可在屏保风格 visual_style 中手动开启）' % (
            VISUAL_LABELS.get(visual, visual), visual)
        return out

    # 5) 来源纳入（仅 normal_listen 下把 audio unknown 升级为允许；播客/教程不放过）
    if audio == 'unknown' and scene == 'normal_listen':
        src_on = False
        if prefs['sources'].get('include_watchlater') and (it.get('in_watchlater') or it.get('source') == 'watchlater'):
            src_on = True
            reasons.append('已纳入稍后再看')
        if prefs['sources'].get('include_liked') and (it.get('in_liked') or it.get('liked') is True):
            src_on = True
            reasons.append('已纳入喜欢/点赞')
        inc_fav = bool(prefs['sources'].get('include_favorite_folders'))
        if (inc_fav or extra_folders) and folders:
            hit = [f for f in folders if any(f == x or x in f for x in extra_folders)]
            if hit and (inc_fav or hit):
                src_on = True
                reasons.append('已纳入收藏夹「%s」' % hit[0][:16])
        if src_on:
            out['allowed'] = True
            out['reason'] = '来源纳入：' + '、'.join(reasons[-2:])
            out['reasons'] = reasons
            return out

    if audio == 'unknown':
        out['reason'] = '证据不足（audio=unknown）：仅手动点播/手动加入时播放'
    elif audio in ('podcast_talk', 'tutorial_asmr'):
        out['reason'] = '默认拒绝：%s（可在设置中放开该音频类别或加白名单）' % AUDIO_LABELS.get(audio, audio)
    else:
        out['reason'] = '音频类别未开启：%s' % AUDIO_LABELS.get(audio, audio)
    out['reasons'] = reasons
    return out


def filter_items(items, prefs=None, entry=None, context='auto', keep_manual=False, scene=None):
    """批量过滤：返回 (kept, dropped)；dropped 里每项附 _gate 结果，便于日志/前端提示。"""
    out, drop = [], []
    p = normalize_prefs(prefs)
    for it in (items or []):
        r = evaluate(it, prefs=p, entry=entry, context=context, scene=scene)
        if r['allowed'] or (keep_manual and r.get('manual_allowed')):
            out.append(it)
        else:
            d = dict(it) if isinstance(it, dict) else {'raw': it}
            d['_gate'] = r
            drop.append(d)
    return out, drop


def visual_rank(it, prefs=None, scene='wallpaper_screensaver'):
    """返回画面风格优先级序号（越小越优先）；不在 prefer_order 的排最后。"""
    p = normalize_prefs(prefs)
    if scene not in p['scenes'] or 'visual_style' not in p['scenes'][scene]:
        scene = 'wallpaper_screensaver'
    order = p['scenes'][scene]['visual_style'].get('prefer_order') or _VISUAL_PREFER_ORDER
    vk = classify(it)['visual_kind']
    return order.index(vk) if vk in order else len(order)


def sort_for_scene(items, prefs=None, entry=None, scene=None, context='auto'):
    """按场景 gate 过滤并按 visual_style.prefer_order 排序（屏保歌单优先炫酷画面）。"""
    p = normalize_prefs(prefs)
    sc = resolve_scene(scene, entry, p)
    kept, dropped = filter_items(items, prefs=p, entry=entry, context=context, scene=sc)
    kept = sorted(kept, key=lambda it: visual_rank(it, p, sc))
    return kept, dropped


def is_allowed(it, prefs=None, entry=None, context='auto', scene=None):
    return bool(evaluate(it, prefs=prefs, entry=entry, context=context, scene=scene).get('allowed'))


def allow_auto(it, prefs=None, entry=None, context='auto', scene=None):
    """自动入口统一单条 gate：BM_LISTENING_FILTER=0 回退；异常放行；复用 evaluate。"""
    if str(os.environ.get('BM_LISTENING_FILTER', '1')).strip().lower() in ('0', 'false', 'off', 'no'):
        return True
    try:
        return bool(is_allowed(it, prefs=prefs, entry=entry, context=context, scene=scene))
    except Exception:
        return True


def filter_auto(items, prefs=None, entry=None, context='auto', scene=None):
    """自动入口统一批量过滤：BM_LISTENING_FILTER=0 回退；异常放行；复用 filter_items。"""
    items = list(items or [])
    if str(os.environ.get('BM_LISTENING_FILTER', '1')).strip().lower() in ('0', 'false', 'off', 'no'):
        return items, []
    try:
        return filter_items(items, prefs=prefs, entry=entry, context=context, scene=scene)
    except Exception:
        return items, []


if __name__ == '__main__':
    import sys
    print('audio kinds:', AUDIO_KINDS)
    print('visual kinds:', VISUAL_KINDS)
    print('scenes:', SCENES)
    print('pref key:', PREF_KEY, 'v:', PREF_VERSION, 'default json length:', len(dump_prefs(default_prefs())))
    if len(sys.argv) > 1:
        with open(sys.argv[1], encoding='utf-8') as f:
            raw = f.read()
        print(json.dumps(evaluate({'title': raw[:80], 'duration': 200}, normalize_prefs(raw)), ensure_ascii=False, indent=2))
