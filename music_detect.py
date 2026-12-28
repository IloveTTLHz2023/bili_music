# -*- coding: utf-8 -*-
"""判断一个视频是不是「能当歌听的音乐视频」。
不只靠音乐分区 tid，而是综合：分区 + 标签(tag) + 标题关键词 + 简介 + 时长窗口。
覆盖拓展来源：MMD 舞蹈曲、MAD·AMV、GMV/游戏集锦音乐混剪、CG 混剪、同人·手书 PV、跨分区翻唱/纯享现场等。
同时剔除：建模展示/配布、制作/剪辑教程、游戏攻略/实况/台词配音、杂谈资讯、ASMR/白噪音、数小时合集长录音。
"""
import re

CORE_MUSIC_TIDS = {3, 28, 29, 30, 31, 59, 130, 193, 243, 265}

# 扩展关注分区（基础倾向分 + 中文类型标签）
EXT_ZONE_BASE = {
    121: (48, 'GMV'),       # GMV 游戏音乐混剪
    24: (44, 'AMV'),        # MAD·AMV
    25: (40, 'MMD'),        # MMD·3D
    47: (30, '手书'),        # 同人·手书
    27: (14, '动画混剪'),     # 动画综合（必须靠标签/标题进一步确认）
    267: (16, '电台'),        # 电台（需过滤助眠与超长合集）
    183: (10, '影视混剪'),    # 影视剪辑（需强音乐标签）
}

# 标签里的音乐强信号（标签精确词权重高于标题模糊子串）
TAG_WEIGHTS = [
    (('翻唱', '男声翻唱', '女声翻唱', '日语翻唱', '中文翻唱', '粤语翻唱', '英文翻唱'), 28),
    (('gmv', '游戏gmv'), 34),
    (('mmd', 'mmd·3d', 'mmd舞蹈'), 30),
    (('amv',), 26),
    (('mad',), 22),
    (('手书',), 26),
    (('歌曲', '原创歌曲', '原创音乐', '好听', '单曲'), 24),
    (('音乐', '音乐分享', '流行歌曲', '华语流行', '古风歌曲', '日文歌曲', '英文歌曲'), 24),
    (('纯音乐', '轻音乐', ' instrumental'), 22),
    (('pv', 'mv', 'pv付'), 22),
    (('bgm', '背景音乐', '歌单bgm'), 22),
    (('ost', '原声', '游戏原声', '动画原声'), 24),
    (('主题曲', '片头曲', '片尾曲', '插曲', 'op', 'ed'), 24),
    (('纯享', '完整版', '无损音质', '高音质', 'hi-res'), 18),
    (('live', '现场', '演唱会', '音乐节'), 22),
    (('remix', '电音', '电子音乐', '混音', '改编曲'), 16),
    (('vocaloid', '虚拟歌姬', '初音未来', '洛天依', '镜音连', '重音teto', 'utau'), 18),
    (('cg混剪', '游戏cg', 'cg', '高燃混剪', '踩点', '踩点混剪'), 20),
]

TITLE_MUSIC_RX = [
    (re.compile(r'翻唱|\bcover\b', re.I), 24),
    (re.compile(r'\b(mv|pv|gmv|mmd|amv|mad)\b|【[^】]*?(mv|pv|mmd|gmv|amv)[^】]*】', re.I), 20),
    (re.compile(r'(原声|ost|bgm|主题曲|片头曲|片尾曲|插曲)', re.I), 22),
    (re.compile(r'(纯享|完整版|无损|高音质|现场|演唱会|\blive\b|演唱会现场)', re.I), 16),
    (re.compile(r'(remix|remake|改编|电音|伴奏|钢琴曲|吉他)', re.I), 14),
    (re.compile(r'《[^《》\n]{1,28}》'), 10),  # 《歌名》书名号格式
]

# 一票否决：教学、模型/制作展示、非歌曲助眠
HARD_REJECT_RX = re.compile(
    r'(教程|教学|零基础|怎么剪|怎么做|如何制作|剪辑课|建模|模型配布|模型展示|动作配布|镜头配布|改模|骨骼绑定|蒙皮|权重绘制|渲染测试|'
    r'制作过程|制作流程|从0开始|工程文件|源码|插件分享|乐理课|编曲教程|混音教程|'
    r'asmr|助眠|白噪音|白噪|哄睡|环境音|颂钵|冥想引导)', re.I)

# 强扣分：杂谈攻略、实况录播、游戏台词、盘点长合集
SOFT_REJECT_WORDS = [
    '游戏攻略', '攻略', '解说', '实况', '游戏杂谈', '杂谈', '吐槽', '测评', '评测', '游戏资讯', '新闻',
    '访谈', '直播回放', '直播录像', '录播', '全程回放', '开箱', '抽卡', '氪金', '搞笑整活', '整活',
    '游戏台词', '台词向', '配音台词', '文案', '语录', '盘点', '排行榜', '乐评', ' reaction', 'reaction', '反应视频',
]
GHOST_WORDS = ['鬼畜', '搞笑', '沙雕']  # 除非明确翻唱/歌曲/纯享，否则不当作纯音乐

MIX_COLLECTION_RX = re.compile(r'(\d+\s*首|一小时|\d+\s*小时|歌单合集|歌曲合集|循环歌单|串烧|连唱|加长版)', re.I)


def parse_sec(d):
    if isinstance(d, (int, float)):
        return float(d)
    s = str(d or '').strip()
    if not s:
        return 0.0
    if ':' in s:
        try:
            parts = [int(float(x)) for x in s.split(':') if x != '']
            sec = 0
            for p in parts:
                sec = sec * 60 + p
            return float(sec)
        except Exception:
            return 0.0
    try:
        return float(s)
    except Exception:
        return 0.0


def _tag_list(it):
    raw = it.get('tag')
    if isinstance(raw, list):
        return [str(x).strip().lower() for x in raw if str(x or '').strip()]
    s = str(raw or '')
    if not s:
        raw2 = it.get('tags')
        if isinstance(raw2, list):
            return [str(x).strip().lower() for x in raw2 if str(x or '').strip()]
    return [x.strip().lower() for x in re.split(r'[,，、]', s) if x.strip()]


def score_music(it, core_tids=None):
    """返回 {'score', 'is_music', 'is_likely', 'ext', 'kind', 'reason'}。"""
    core = core_tids if core_tids is not None else CORE_MUSIC_TIDS
    try:
        tid = int(it.get('tid') or it.get('typeid') or 0)
    except Exception:
        tid = 0
    tname = str(it.get('tname') or it.get('typename') or '').strip()
    tname_v2 = str(it.get('tname_v2') or '')
    title = str(it.get('title') or '')
    desc = str(it.get('desc') or '')[:160]
    tags = _tag_list(it)
    tag_set = set(tags)
    tag_text = ' '.join(tags)
    dur = parse_sec(it.get('duration'))
    all_text = title + ' ' + tname + ' ' + tname_v2 + ' ' + tag_text + ' ' + desc

    # 1) 核心音乐分区：保持原有判定，不破坏原逻辑
    if tid in core or tname_v2.startswith('音乐') or '/音乐' in tname_v2 or tname == '音乐':
        return {'score': 100, 'is_music': True, 'is_likely': False, 'ext': False, 'kind': tname or '音乐', 'reason': '核心音乐分区'}

    # 2) 一票否决项（教程/模型展示/助眠噪音）
    if HARD_REJECT_RX.search(all_text):
        return {'score': 5, 'is_music': False, 'is_likely': False, 'ext': False, 'kind': None, 'reason': '教学/制作展示/助眠非听歌'}

    # 3) 合集/数小时长音频：不是单曲，别塞进单曲歌单循环
    if dur > 960 and (MIX_COLLECTION_RX.search(title) or dur > 1800):
        return {'score': 15, 'is_music': False, 'is_likely': False, 'ext': False, 'kind': '长合集', 'reason': '多首合集/超长音频非单曲'}
    if dur > 1200 and tid not in (29, 193):
        return {'score': 20, 'is_music': False, 'is_likely': False, 'ext': False, 'kind': '超长视频', 'reason': '超长视频非单曲'}

    score = 0
    kind = None

    # 分区基础倾向分
    if tid in EXT_ZONE_BASE:
        score += EXT_ZONE_BASE[tid][0]
        kind = EXT_ZONE_BASE[tid][1]
    elif tname in ('GMV',):
        score += 48; kind = 'GMV'
    elif tname in ('MAD·AMV', 'MAD'):
        score += 44; kind = 'AMV'
    elif tname in ('MMD·3D', 'MMD'):
        score += 40; kind = 'MMD'
    elif tname == '同人·手书':
        score += 30; kind = '手书'

    # 标签加分（强信号，上限 55）
    tag_gain = 0
    for keys, w in TAG_WEIGHTS:
        hit = False
        for k in keys:
            kk = k.strip()
            if kk in tag_set:
                hit = True; break
            # 对复合标签允许子串匹配（如「翻唱总动员」「GMV混剪」）
            if len(kk) >= 2 and any(kk in tg for tg in tags if len(tg) <= 18):
                hit = True; break
        if hit:
            tag_gain += w
            # 优先把来源类型标出来
            if kk_lower_kind(keys):
                kind = kk_lower_kind(keys) or kind
    score += min(55, tag_gain)

    # 标题加分（上限 35）
    t_gain = 0
    for rx, w in TITLE_MUSIC_RX:
        if rx.search(title):
            t_gain += w
    score += min(35, t_gain)

    # 类型标签识别补充（当分区不是扩展分区时）
    tl_low = title.lower()
    if any('mmd' in tg for tg in tags) or 'mmd' in tl_low or tname == 'MMD·3D':
        kind = 'MMD'
    elif 'gmv' in tag_set or 'gmv' in tl_low or tname == 'GMV':
        kind = 'GMV'
    elif '手书' in tag_set or '手书' in title or tname == '同人·手书':
        kind = kind if kind in ('MMD', 'GMV') else '手书'

    # 时长窗口适配（单曲一般 45s~12min）
    if 70 <= dur <= 480:
        score += 8
    elif 40 <= dur < 70 or 480 < dur <= 900:
        score += 2
    elif 0 < dur < 40:
        score -= 28
    elif dur > 900:
        score -= 28

    # 杂谈/攻略/台词类重扣分
    reject_hits = sum(1 for w in SOFT_REJECT_WORDS if w and (w.strip() in title or w.strip() in tag_text))
    if reject_hits:
        score -= min(60, 28 * reject_hits)

    # 鬼畜/搞笑整活（除非明确翻唱/歌曲/纯享）
    has_strong_song = ('翻唱' in tag_text or '歌曲' in tag_text or '纯享' in tag_text
                       or re.search(r'翻唱|纯享', title))
    if not has_strong_song and any(w in all_text for w in GHOST_WORDS):
        score -= 45

    # 跨分区无标签无标题音乐信号的日常/游戏纯片段：分不高自然进不了音乐
    is_music = score >= 65
    is_likely = (40 <= score < 65) and not (dur > 900 or dur < 35)
    ext = bool(is_music)  # 走到这里且分数达标即为核心音乐区之外的「拓展音乐」
    return {
        'score': int(score), 'is_music': is_music, 'is_likely': is_likely,
        'ext': ext, 'kind': kind or tname or '拓展曲源',
        'reason': ('拓展音乐视频' if is_music else ('疑似配乐视频' if is_likely else '非纯听歌向')),
    }


def kk_lower_kind(keys):
    """根据命中的标签组给出简洁的来源类型标签。"""
    k0 = keys[0].strip().lower()
    mapping = {
        '翻唱': '翻唱', 'gmv': 'GMV', 'mmd': 'MMD', 'amv': 'AMV', 'mad': 'MAD',
        '手书': '手书', 'cg混剪': 'CG混剪', '游戏cg': 'CG混剪', 'cg': 'CG',
    }
    return mapping.get(k0)
