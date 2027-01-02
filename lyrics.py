#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""歌词匹配：B 站 AI 字幕（与音频同源、时间轴最准）优先，网易云 LRC 兜底。

给 player.html 的 /api/lyrics/<key> 用：
  {"ok": true, "source": "bilibili"|"netease", "source_name": "...",
   "match": "歌名 - 歌手", "lines": [[t, "歌词"], ...]}
B 站字幕的每行是 [t, "歌词", end]。
"""
import os
import re
import json
import ast
import time
import array
import difflib
import unicodedata
import threading
import subprocess
import base64
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

import app
import paths

BASE = paths.resource_root()
LYRIC_DIR = paths.dir('lyrics')
os.makedirs(LYRIC_DIR, exist_ok=True)

UA = app.UA
_LOCK = threading.RLock()
_MEM = {}


# ----------------------------------------------------------------------------
# 标题 → 歌名候选
# ----------------------------------------------------------------------------
_NOISE_RE = re.compile(
    r'(?:AI|ai|Ai)?翻唱版|翻唱|翻调|翻奏|纯享版|纯享|完整版|重制版|重编曲|高燃|洗脑|神级|无损|'
    r'动态歌词|歌词版|歌词|字幕|中字|双语|双字|罗马音|现场版|官方版|官方|超清|高清|4K|60FPS|1080P|'
    r'卡拉\s*[oO][kK]|纯伴奏|伴奏|消音|纯音乐|片头曲|片尾曲|插曲|主题曲|剧场版|剪辑|混剪|音乐|终极复刻|入坑曲|演唱|同台|首次|原来|听过|'
    r'(?<![A-Za-z])(?:cover(?:ed)?|covering)(?:\s+by)?(?![A-Za-z])', re.I)
_DECOR_RE = re.compile(r'【[^】]*】|\[[^\]]*\]|「[^」]*」|『[^』]*』|（[^）]*）|\([^)]*\)|<[^>]*>|《[^》]*》|“[^”]*”')
_BRACKET_INNER_RE = re.compile(r'[【\[（(「『]([^】\]）)」』]{1,40})[】\]）)」』]')
_EXTRA_BR_RE = re.compile(
    r'《([^《》]{1,40})》|<([^<>\n]{2,36})>|“([^”]{1,36})”|‘([^’]{1,36})’|'
    r'(?<![A-Za-z0-9_])\'([^\']{2,36})\'(?![A-Za-z0-9_])|"([^"\n]{2,36})"')
_INNER_CREDIT_RE = re.compile(r'[（(]\s*(?:原唱|原曲|原作|cover|翻唱|feat\.?|钢琴谱|乐谱|谱)\s*[:：]?[^)）]*[)）]|[,，、\s]*(?:钢琴谱|乐谱|曲谱)$', re.I)
_CREDIT_ARTIST_RE = re.compile(r'(?:原唱|原曲)\s*[:：]\s*([^)）\s]{2,20})')
_LATIN_PHRASE_RE = re.compile(r"[A-Za-z][A-Za-z0-9'!?-]*(?:[ \t]+[A-Za-z][A-Za-z0-9'!?-]*){0,5}")
_REPEAT_PAIR_RE = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,}(?:-[A-Za-z]{2,})*)(?:[ \t]+\1)+(?![A-Za-z0-9])", re.I)
_LATIN_SINGLE_BAD = {'live', 'cover', 'covered', 'ver', 'version', 'official', 'mv', 'feat', 'ft', 'from', 'by', 'band', 'bgm', 'dj', 'ai', 'pop', 'rock', 'kpop', 'jpop', 'hip', 'hop', 'rap', 'ost', 'op', 'ed', 'pv', 'mmd', 'cut', 'tv', 'size', 'demo', 'remix', 'mix'}
_LATIN_STOP_PHRASES = {
    'live', 'live ver', 'ver', 'version', 'official', 'official video', 'official mv', 'mv', 'hd', '4k',
    'city pop', 'citypop', 'j pop', 'jpop', 'k pop', 'kpop', 'punk', 'rock', 'metal', 'band', 'feat', 'ft',
    'featuring', 'cover', 'covered by', 'from', 'by', 'and', 'the', 'for', 'with', 'on', 'in', 'of',
}


def _filler_re_test(pc):
    return bool(re.search(r'你我他她这那|啊{2}|什么|为什么', pc))


def _all_bracket_inners(t):
    """提取所有括号/书名号/引号/尖括号内文本（保持出现顺序，去重）。"""
    found = []
    spans = []
    for m in _BRACKET_INNER_RE.finditer(t):
        found.append(m.group(1).strip())
        spans.append((m.start(), m.end()))
    for m in _EXTRA_BR_RE.finditer(t):
        if any(s <= m.start() < e for s, e in spans):
            continue
        for g in m.groups():
            if g and g.strip():
                found.append(g.strip())
                break
    out, seen = [], set()
    for s in found:
        # 括号内容本身就是「原唱：IU / 原曲：xxx」信息头时不作为歌名（歌手已由 _CREDIT_ARTIST_RE 提取）
        if re.match(r'^\s*(?:原唱|原曲|原作|翻唱|feat\.?)\s*[:：]', s, re.I):
            continue
        s = _INNER_CREDIT_RE.sub('', s).strip(' -_|、,，.!?！？')
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s)
    return out
_NOISE_BRACKET_RE = re.compile(
    r'真心为你|翻唱|纯音乐|无人声|伴奏|轻音乐|器乐|独奏|钢琴曲|钢琴谱|乐谱|纯享|歌词|字幕|中字|双语|双字|罗马音|高清|超清|剪辑|混剪|剧场|片头|片尾|插曲|主题|'
    r'鲨歌|歌回|歌枠|夢ノ結唱|VOCALOID|ボカロ|Synthesizer\s*V|SynthV|CeVIO|VoiSona|UTAU|'
    r'難易度|难度|SSS|挑战赛|大赛|比赛|活动|企划|复刻|入坑|'
    r'MV|mv|AMV|amv|MAD|mad|Cover|cover|COVER|Live|LIVE|live|版本|现场|完整|AI', re.I)
_S2T_MAP = None
_T2S_MAP = None


def _s2t_maps():
    global _S2T_MAP, _T2S_MAP
    if _S2T_MAP is None:
        _S2T_MAP, _T2S_MAP = {}, {}
        try:
            with open(os.path.join(BASE, 's2t.json'), 'r', encoding='utf-8') as f:
                raw = json.load(f)
            for k, v in (raw or {}).items():
                if isinstance(k, str) and isinstance(v, str) and len(k) == 1 and len(v) == 1:
                    _S2T_MAP[k] = v
                    _T2S_MAP.setdefault(v, k)
        except Exception:
            pass
    return _S2T_MAP, _T2S_MAP


def _to_trad(s):
    m, _ = _s2t_maps()
    return ''.join(m.get(ch, ch) for ch in (s or ''))


def _to_simp(s):
    """W69-S2：繁体 -> 简体归一（只在内部比对/打轴时使用，不改写原词文本）。"""
    _, t2s = _s2t_maps()
    if not t2s:
        return s or ''
    return ''.join(t2s.get(ch, ch) for ch in (s or ''))


_TRACK_INDEX_RE = re.compile(
    r'^\s*(?:(?:[Pp]\s*\d{1,3}|第\s*\d{1,3}\s*[曲首集])\s*[.、．:：\-_）)\]]?'
    r'|\d{1,3}(?:\s*[.、．:：\-_）)\]]|\s+))\s*')
_COLLECTION_NOISE_RE = re.compile(
    r'(?:网易云|QQ音乐|酷狗|酷我)?(?:超火|超燃|热门|最新|经典|怀旧|宝藏|神级)?(?:古风|华语|流行|粤语|国语|英文|日文|二次元|民谣|摇滚|说唱|网络)?(?:歌曲|音乐|金曲|热歌|歌单)?\s*TOP\s*\d{1,3}'
    r'|开口跪|戏腔太?惊艳了?|歌单|合集|合辑|串烧|连唱|连播|联播|完整版|高清|无损|高音质|纯享|单曲循环', re.I)


def _strip_track_index(s):
    """剥离曲目前缀序号（24.无归-叶里 / P2 / 第2集 → 干净主体）；不误伤 3月9日 这类数字开头歌名。"""
    t = str(s or '').strip()
    t2 = _TRACK_INDEX_RE.sub('', t).strip(' -_|·')
    return t2 if len(_norm(t2)) >= 2 else t


_GENERIC_PART_RE = re.compile(
    r'^(?:原片|原版|完整版|高清|修复版?|重制版?|官方版?|正片|片段|上集?|下集?|中集?|无修|原画|'
    r'字幕版?|mv|live|现场版?|合集|合集版|备份|投稿|视频|版)$', re.I)


def _part_title_of(item):
    """当前分P的干净标题；分P为空、纯序号（P2/第2集）或通用占位名（原片/完整版/修复）时返回 ''。"""
    it = item if isinstance(item, dict) else {}
    part = str(it.get('part_title') or it.get('part') or '').strip()
    if not part or re.fullmatch(r'(?:[Pp]?\s*\d+|第\s*\d+\s*[集Pp曲首]?)', part):
        return ''
    if _GENERIC_PART_RE.match(part):
        return ''
    return _strip_track_index(part)


def _primary_search_title(item):
    """搜索主源：多P当前分P标题优先；单曲/无分P名时用主标题并剔除合集噪声词。"""
    it = item if isinstance(item, dict) else {}
    pt = _part_title_of(it)
    if pt:
        return pt
    raw = str(it.get('title') or it.get('search_title') or it.get('main_title') or '')
    if _COLLECTION_NOISE_RE.search(raw):
        raw = _COLLECTION_NOISE_RE.sub(' ', raw)
    return re.sub(r'\s+', ' ', raw).strip(' -_|')


def _clean_query_text(s):
    s = unicodedata.normalize('NFKC', s or '')
    s = s.replace('、', ' ').replace('·', ' ').replace(',', ' ').replace('，', ' ')
    s = s.replace('&', ' ').replace('+', ' ')
    s = re.sub(r'[^\w\u3040-\u30ff\u4e00-\u9fff\s\-\'!?]', ' ', s)
    s = re.sub(r'\s+', ' ', s).strip(' -_|')
    return s


def extract_song_candidates(title, upper=''):
    """从视频标题里提取可能的歌名，按可信度排序。
    支持「角色/歌手 - 外文歌名 ／ 日文副标题 （ 原唱歌手 ）」等混合标题：
    右侧真正歌名优先，斜杠副标题拆开各给候选，同时生成带括号歌手名/角色名的组合查询。
    """
    raw = unicodedata.normalize('NFKC', title or '')
    t = _strip_track_index(raw.strip())
    out = []
    seen = set()

    def add(s, limit=48):
        s = _clean_query_text(s)
        s = re.sub(r'^(?:AI\s*)?(?:高松灯|翻唱)\s+', lambda m: m.group(0) if len(s) < 8 else '', s) if False else s
        s = s.strip(' -_|、,，.!?！？')
        if not s or len(s) > limit:
            if len(s) > limit:
                s = s[:limit].strip(' -_|')
            if not s:
                return
        key = s.lower()
        if key in seen or re.fullmatch(r'[\W_]+', s):
            return
        if re.fullmatch(r'(?i)卡拉\s*ok|纯伴奏|伴奏|instrumental|karaoke|bgm', s):
            return
        if s.lower() == (upper or '').strip().lower() and len(s) < 8:
            return
        seen.add(key)
        out.append(s)

    # 括号里的歌手名提示（例如 （ arianne schreiber ）、（原唱：IU））
    artist_hints = []
    for ma in _CREDIT_ARTIST_RE.findall(t):
        ma = ma.strip(' -_|')
        if ma and not _NOISE_BRACKET_RE.search(ma) and ma.lower() not in [a.lower() for a in artist_hints]:
            artist_hints.append(ma)
    all_inners = _all_bracket_inners(t)
    for inner in all_inners:
        if _NOISE_BRACKET_RE.search(inner):
            continue
        if re.search(r'[A-Za-z]{3,}', inner) and len(inner) <= 36:
            if inner.lower() not in [a.lower() for a in artist_hints]:
                artist_hints.append(inner)

    tier_top, tier_body, deferred_br, tier_tail = [], [], [], []

    # 1) 《歌名》最可靠，放最前
    for m in re.finditer(r'《([^《》]{1,40})》', t):
        c0 = _INNER_CREDIT_RE.sub('', m.group(1)).strip(' -_|')
        if c0 and not _NOISE_BRACKET_RE.search(c0):
            tier_top.append(c0)
            add(c0)

    # 1.5) 干净括号/引号候选：含假名/多词拉丁放第一梯队；中文短歌名（含译名）紧随其后（排在杂句长尾之前）
    for inner in all_inners:
        s0 = inner.strip(' -_|')
        if not s0 or _NOISE_BRACKET_RE.search(s0):
            continue
        if re.fullmatch(r'[\d\.\s%]+', s0) or s0.lower() == (upper or '').strip().lower():
            continue
        # 单字 CJK 歌名（如「恋」「炎」「奏」）允许进入候选；拉丁仍至少 2 个字母
        if not re.search(r'[぀-ヿ一-鿿]|[A-Za-z]{2,}', s0):
            continue
        c = _clean_query_text(s0).strip(' -_|')
        has_cjk = bool(re.search(r'[぀-ヿ一-鿿]', c))
        if len(c) < 1 or (not has_cjk and len(_norm(c)) < 2):
            continue
        if re.fullmatch(r'(?:日本|中国|韩国|朝鲜|北朝鲜|南朝鲜|南韩|北韩|英语|日语|日文|国语|粤语|音乐|歌曲|歌单|合集|串烧|纯享|版|翻调)', c):
            continue
        if re.fullmatch(r'[A-Za-z\s\.&]+', c) and ' ' not in c.strip() and s0 in (upper or ''):
            continue
        # 标题最前面的【...】多为 UP 主/栏目/歌手标签（如【Hanser】【冰兔】），无假名且无《》时不抢第一梯队
        is_lead_tag = t.startswith(('【', '[')) and t.find(s0) >= 0 and t.find(s0) < 4 and not re.search(r'[぀-ヿ]', c)
        is_hi = bool(re.search(r'[぀-ヿ]', c) or re.search(r'[A-Za-z]{2,}\s+[A-Za-z]{2,}', c))
        if is_hi and not is_lead_tag:
            tier_top.append(c)
            add(c)
        elif is_lead_tag:
            # 前导歌手/UP 标签：作为歌手提示参与组合查询，不占用歌名前排
            if c not in artist_hints:
                artist_hints.append(c)
        else:
            deferred_br.append(c)

    # 2) 去括号与噪声词后的主体
    body = _DECOR_RE.sub(' ', t)
    body = _NOISE_RE.sub(' ', body)
    body = re.sub(r'\s+', ' ', body).strip(' -_|')
    dash_parts = [p.strip() for p in re.split(r'\s*[-–—|]\s*', body) if p.strip()]

    def _clean_part(p):
        p = re.sub(r'(?i)(?<![A-Za-z])(?:feat(?:uring)?\.?)\s+[A-Za-z0-9\.\-\s&]+$', ' ', p)
        p = re.sub(r'(?i)\s+from\s+[A-Za-z0-9\.\-\s&]+$', ' ', p)
        p = _clean_query_text(_NOISE_RE.sub(' ', _DECOR_RE.sub(' ', p)))
        return p.strip(' -_|')

    main_part = body
    left_hint = ''
    clean_dash = [_clean_part(p) for p in dash_parts]
    clean_dash = [p for p in clean_dash if p and len(_norm(p)) >= 2]
    if len(clean_dash) >= 2:
        def _part_rank(pair):
            p = pair[1]
            latin = len(re.findall(r'[A-Za-z]{2,}', p))
            pen = bool(re.search(r'(?i)\b(?:feat|from|by)\b', p)) * 10
            # 短而干净的拉丁多词组（常为 My Way / See You Again 等歌名）不应输给含人名长串
            return (pen == 0, latin >= 2, len(p), latin)
        idx = max(range(len(clean_dash)), key=lambda i: _part_rank((i, clean_dash[i])))
        main_part = clean_dash[idx]
        other = [clean_dash[i] for i in range(len(clean_dash)) if i != idx]
        if other and len(other[0]) <= 20:
            left_hint = other[0]

    sub_parts = [p.strip() for p in re.split(r'\s*(?:/|／|~|〜|》|「|」)\s*', main_part) if p.strip()]
    sub_clean = [_clean_query_text(p).strip(' -_|') for p in sub_parts]
    sub_clean = [s for s in sub_clean if s and len(_norm(s)) >= 2]

    lead_latin = ''
    if re.search(r'[一-鿿]', body) and re.match(r'^\s*[A-Za-z]', body):
        ml = re.match(r"^([A-Za-z][A-Za-z0-9'!?]*(?:[ \t]+[A-Za-z][A-Za-z0-9'!?]*){1,5})(?=\s|[一-鿿]|$)", body)
        if ml:
            cand_l = ml.group(1).strip()
            if cand_l.lower() not in _LATIN_STOP_PHRASES and not re.search(r'(?i)\b(?:feat|from)\b', cand_l):
                lead_latin = cand_l
                tier_body.append(lead_latin)
                add(lead_latin)

    # 破折号拆出的各干净部分按原标题顺序全部进入前部候选（避免只押注最长的一段导致漏歌名）
    ordered_dash = []
    for cd in clean_dash:
        cd_s = re.sub(r'^[xX×]\s+', '', cd).strip()
        if 2 <= len(_norm(cd_s)) <= 40 and cd_s.lower() != (upper or '').lower():
            if not re.search(r'(?i)\b(?:feat|from)\b', cd_s) and cd_s not in ordered_dash:
                ordered_dash.append(cd_s)

    if len(ordered_dash) >= 2:
        joined_d = ' '.join(sub_clean) if len(sub_clean) > 1 else ''
        for s in ([joined_d] if joined_d else []) + ordered_dash + sub_clean:
            if s and s not in tier_body:
                tier_body.append(s)
                add(s)
    elif sub_clean:
        if len(sub_clean) > 1:
            tier_body.append(' '.join(sub_clean))
            add(' '.join(sub_clean))
        for sc in sub_clean:
            if len(_norm(sc)) >= 2:
                tier_body.append(sc)
                add(sc)
    elif main_part:
        main_clean = re.sub(r'^[xX×]\s+', '', main_part).strip()
        tier_body.append(main_clean)
        add(main_clean)

    # 混合中英文长句里的拉丁歌名短语（多词如 one last kiss、单词如 Lemon/Dynamite、连字符重复如 DDU-DU DDU-DU）
    latin_extra = []
    for rp in _REPEAT_PAIR_RE.findall(body):
        if len(rp) >= 5 and rp.lower() not in latin_extra and rp.lower() not in [x.lower() for x in latin_extra]:
            latin_extra.append(rp)
    for ph in _LATIN_PHRASE_RE.findall(body):
        ph_c = ph.strip()
        if ph_c.lower() in _LATIN_STOP_PHRASES or re.search(r'(?i)\b(?:feat|from|live|ver|official)\b', ph_c):
            continue
        if ph_c.lower() in _LATIN_SINGLE_BAD:
            continue
        if len(ph_c) >= 4 and re.search(r'[A-Za-z]{3,}', ph_c) and ph_c.lower() not in [x.lower() for x in latin_extra]:
            latin_extra.append(ph_c)
    # 干净拉丁短语放在粘连的中英文混合长串之前（如「声优示范Lemon正确唱法」优先搜 Lemon 而不是整串或「声优」）
    for ph_c in reversed(latin_extra[:4]):
        if ph_c in tier_body:
            tier_body.remove(ph_c)
        tier_body.insert(0, ph_c)

    # 「非常艰难的唱了一首红莲华 / 翻唱了夜に駆ける」无空格叙述句：拆取唱/翻唱了后面的歌名实体
    tail_tokens = []
    for piece in re.split(r'(?:唱了一首|翻唱了一首|翻唱了|唱了|听过一首)', body):
        pc = _clean_query_text(piece).strip(' -_|的')
        pc = re.sub(r'^(?:一首|那首|这首|这)', '', pc).strip()
        if 2 <= len(pc) <= 12 and re.search(r'[぀-ヿ一-鿿]', pc) and not _filler_re_test(pc):
            if pc not in tail_tokens and pc not in tier_body:
                tail_tokens.append(pc)

    # 按空白拆出的短 CJK/假名实体词（如「同台 打上花火」里的「打上花火」）加入主体候选
    space_tokens = []
    for tok in re.split(r'\s+', body):
        tok = _clean_query_text(tok).strip(' -_|xX')
        if 2 <= len(tok) <= 12 and re.search(r'[぀-ヿ一-鿿]', tok) and not re.search(r'的你|我的|首次|同台|翻|唱|现场|日语|中文|版$', tok):
            if tok not in space_tokens:
                space_tokens.append(tok)

    # 判断主体候选是否像口号/叙述废话（含叠字感叹、长句或口语），废话多时优先用括号里的短歌名
    def _filler_like(s):
        return bool(re.search(r'[啊呀呜哈]{2,}|救命|版$|难度|挑战|你听过|为什么|原来|的.{0,4}是', s)) or len(s) > 15

    for tt in tail_tokens:
        if tt not in tier_body:
            tier_body.insert(0, tt)

    early_deferred = [d for d in deferred_br if (len(d) <= 12 and (len(d) >= 2 or re.search(r'[一-鿿]', d)) and d not in (upper or ''))][:3]
    # tier_top（《》/假名/多词拉丁括号）仍最优先；括号短歌名在主体非废话时紧随其后，主体像废话时排在主体前
    ordered_body_core = []
    if early_deferred and (not tier_top or _filler_like(tier_body[0] if tier_body else '')):
        for x in tier_top + space_tokens[:2] + early_deferred + tier_body + space_tokens[2:]:
            if x and x not in ordered_body_core:
                ordered_body_core.append(x)
    else:
        for x in tier_top + space_tokens[:3] + tier_body[:2] + early_deferred[:2] + tier_body[2:] + space_tokens[3:]:
            if x and x not in ordered_body_core:
                ordered_body_core.append(x)
    tier_body = ordered_body_core
    deferred_rest = [d for d in deferred_br if d not in tier_body]

    core_q = lead_latin or next((s for s in sub_clean if len(s) >= 2), early_deferred[0] if early_deferred else (tier_body[0] if tier_body else ''))
    if core_q and len(core_q) < 40:
        if core_q not in tier_body:
            tier_body.append(core_q)
        add(core_q)

    # 感叹号/问号/顿号等分隔的独立词组紧随主体歌名（不按空格切分，防止 one last kiss 被切成 one / last）
    punct_parts = [p.strip(' -_|') for p in re.split(r'[!！?？…、，,。;；:：]+', body) if p.strip(' -_|')]
    clean_short = []
    for p in punct_parts:
        pc = _clean_query_text(p).strip(' -_|')
        if len(pc) < 2 or len(pc) > 26 or len(_norm(pc)) < 2:
            continue
        # 含明显口语代词的长句更像感想文案而非歌名
        if len(pc) > 8 and re.search(r'[你我他她这那]|什么|为什么', pc):
            continue
        if re.fullmatch(r'(?:摇滚|金属|朋克|电子|抒情|官方|现场|完整)?版', pc):
            continue
        if pc.lower() in ('city', 'pop', 'rock', 'jazz', 'funk', 'soul', 'edm', 'hiphop', 'jpop', 'citypop'):
            continue
        if pc not in clean_short:
            clean_short.append(pc)

    # 尾部：歌手组合候选 + 其余中文括号候选 + 原样主体兜底
    for ah in artist_hints[:2]:
        if core_q and ah.lower() not in [b.lower() for b in tier_top + tier_body]:
            tier_tail.append(core_q + ' ' + ah)
            add(core_q + ' ' + ah)
    if core_q and left_hint and core_q.lower() != left_hint.lower():
        tier_tail.append(core_q + ' ' + left_hint)
        add(core_q + ' ' + left_hint)
        trad = _to_trad(left_hint)
        if trad != left_hint:
            tier_tail.append(core_q + ' ' + trad)
            add(core_q + ' ' + trad)
    rest = _clean_query_text(body)
    if rest:
        tier_tail.append(rest)
        add(rest)
    tier_tail.extend(deferred_rest)

    ordered = []
    for s in (tier_top + tier_body + clean_short[:3] + tier_tail):
        s2 = _clean_query_text(str(s)).strip(' -_|、,，.!?！？')
        s2 = re.sub(r'^[xX×]\s+', '', s2).strip()
        ok_len = len(_norm(s2)) >= 1 and bool(re.search(r'[一-鿿]', s2)) if len(s2) == 1 else len(_norm(s2)) >= 2
        if s2 and ok_len and s2 not in ordered and s2.lower() not in ('纯音乐', '无人声', '伴奏'):
            if re.fullmatch(r'(?:摇滚|金属|朋克|电子|流行|抒情|官方|现场|完整|纯享)?版', s2):
                continue
            ordered.append(s2)
    return ordered[:10]


_TAG_CACHE = {}
_TAG_LOCK = threading.Lock()
_TAG_NOISE_RE = re.compile(
    r'^(?:发现宝藏动漫|发现宝藏|宝藏动漫|宝藏|动漫|动画|音乐|翻唱|唱歌|二次元|鬼畜|混剪|娱乐|日常|'
    r'演奏|乐器|吉他|钢琴|原创|音乐现场|虚拟主播|翻唱歌曲|我的音乐|听歌|歌曲|日系|日语|高音质|无损|音质|烂活)$',
    re.I)


def _title_ambiguous(item):
    """标题同时含拉丁词与中文/日文段（如「KiLLKiSS 钻石星尘 Cover.」）时，可能存在多首同名/混剪歧义。"""
    body = _clean_query_text(item.get('title') or '')
    body = _NOISE_RE.sub(' ', body)
    lat = re.findall(r"[A-Za-z][A-Za-z0-9'!?]{2,}(?:\s+[A-Za-z][A-Za-z0-9'!?]{2,}){0,2}", body)
    cjk = re.findall(r'[\u3040-\u30ff\u4e00-\u9fff]{2,}', body)
    return bool(lat and cjk)


def _video_tags(item):
    """读取 B 站视频标签（常含原曲/乐队/角色名，用于混合标题补全查询词），带 30 分钟缓存。"""
    bvid = (item.get('bvid') or '').strip()
    if not bvid or not bvid.startswith('BV'):
        return []
    now = time.time()
    with _TAG_LOCK:
        ent = _TAG_CACHE.get(bvid)
        if ent and now - ent[0] < 1800:
            return list(ent[1])
    tags = []
    try:
        op, _ = app.build_opener(app.full_cookie())
        j = app.jget(op, 'https://api.bilibili.com/x/tag/archive/tags?bvid=' + bvid)
        for x in (j or {}).get('data') or []:
            name = str(x.get('tag_name') or '').strip()
            if 2 <= len(name) <= 14 and not re.fullmatch(r'[\d\s]+', name) and not _TAG_NOISE_RE.match(name):
                tags.append(name)
    except Exception:
        tags = []
    with _TAG_LOCK:
        _TAG_CACHE[bvid] = (now, tags)
    return list(tags)


# ----------------------------------------------------------------------------
# B 站 AI / CC 字幕
# ----------------------------------------------------------------------------
_MUSIC_ONLY_RE = re.compile(r'^(音乐|纯音乐|音楽|楽曲|music|bgm|配乐|伴奏|\[音乐\]|\(音乐\))$', re.I)


_SPEECH_NOISE_RE = re.compile(
    r'^(?:大家好|哈喽|嗨|喂|嗯|啊|那个|欢迎来到|感谢观看|字幕|翻译|校对|压制|轴|音乐|纯音乐|bgm|配乐|掌声|鼓掌声|笑声)$', re.I)


def _fetch_bili_subtitle(item, mode='orig'):
    """拉取 B 站平台字幕（修正为 WBI 签名 /x/player/wbi/v2 并带登录 Cookie 拉正文）。

    实测未签名的 /x/player/v2 会随机返回其它视频的字幕（串轨脏数据），WBI 签名后同一视频多次返回完全一致。
    mode='orig'：UP 主/CC 字幕或 ai_type=0 原声识别轨（真·原词），过滤音乐占位行与少量废轨。
    mode='translate'：ai_type=1 平台 AI 翻译轨（如日语演讲下的 ai-zh 是中文译文），单独作为翻译源。
    """
    bvid = item.get('bvid') or ''
    cid = item.get('cid') or 0
    aid = item.get('aid') or item.get('avid') or 0
    if not cid:
        try:
            cid = app.resolve_cid(item)
        except Exception:
            cid = 0
    if not bvid or not cid:
        return None
    op, _ = app.build_opener(app.full_cookie())
    if not aid:
        try:
            vj = app.jget(op, 'https://api.bilibili.com/x/web-interface/view?bvid=' + bvid, retries=2)
            aid = (vj.get('data') or {}).get('aid') or 0
        except Exception:
            aid = 0
    try:
        from interact import _wbi_sign
        params = _wbi_sign({'bvid': bvid, 'cid': cid, 'aid': aid})
        url = 'https://api.bilibili.com/x/player/wbi/v2?' + urllib.parse.urlencode(params)
    except Exception:
        url = 'https://api.bilibili.com/x/player/wbi/v2?bvid=%s&cid=%s&aid=%s' % (bvid, cid, aid)
    j = app.jget(op, url, retries=2)
    subs = ((j.get('data') or {}).get('subtitle') or {}).get('subtitles') or []
    if not subs:
        return None

    order = ['zh-CN', 'zh-Hans', 'zh-Hant', 'zh-TW', 'zh', 'ja', 'en-US', 'en',
             'ai-zh', 'ai-ja', 'ai-en', 'ai-de']
    want = _item_langs(item)
    want0 = want[0] if want else ''

    def _lang_match(lan):
        base = str(lan or '').replace('ai-', '').lower()
        if not want0:
            return False
        return base.startswith(want0)

    if mode == 'translate':
        cands = [s for s in subs if s.get('ai_type') == 1]
        t_order = ['ai-zh', 'ai-en', 'ai-ja']
        cands.sort(key=lambda s: t_order.index(s.get('lan')) if s.get('lan') in t_order else 50)
    else:
        cc = [s for s in subs if not str(s.get('lan') or '').startswith('ai-') and s.get('ai_type') != 1]
        ai0 = [s for s in subs if str(s.get('lan') or '').startswith('ai-') and s.get('ai_type') == 0]
        cc.sort(key=lambda s: (0 if _lang_match(s.get('lan')) else 1,
                               order.index(s.get('lan')) if s.get('lan') in order else 50))
        ai0.sort(key=lambda s: (0 if _lang_match(s.get('lan')) else 1,
                                order.index(s.get('lan')) if s.get('lan') in order else 50))
        cands = cc[:2] + ai0[:2]

    best = None
    ck_full = app.full_cookie()
    for s in cands[:3]:
        u = s.get('subtitle_url') or ''
        if not u:
            continue
        if u.startswith('//'):
            u = 'https:' + u
        elif u.startswith('/'):
            u = 'https://aisubtitle.hdslb.com' + u
        req = urllib.request.Request(u, headers={
            'User-Agent': UA, 'Referer': 'https://www.bilibili.com/video/' + bvid, 'Cookie': ck_full,
        })
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                sj = json.loads(r.read().decode('utf-8', 'replace'))
        except Exception as e:
            app.log('subtitle json fetch failed:', repr(e)[:100])
            continue
        body = sj.get('body') or []
        music_lines, loose_lines = [], []
        for b in body:
            if not isinstance(b, dict):
                continue
            raw = str(b.get('content') or '').strip()
            is_sung = '♪' in raw
            txt = raw.replace('♪', ' ')
            txt = re.sub(r'\s+', ' ', txt).strip()
            if not txt or _MUSIC_ONLY_RE.match(txt) or _SPEECH_NOISE_RE.match(txt):
                continue
            try:
                t0 = round(float(b.get('from') or 0), 2)
                t1 = round(float(b.get('to') or 0), 2)
            except Exception:
                continue
            item_l = [t0, txt, t1]
            if is_sung:
                music_lines.append(item_l)
            if len(re.sub(r'\W', '', txt)) >= 2:
                loose_lines.append(item_l)
        music_lines.sort(key=lambda x: x[0])
        loose_lines.sort(key=lambda x: x[0])
        is_ai = str(s.get('lan') or '').startswith('ai-') or s.get('ai_type') is not None and s.get('ai_type') != 0
        if mode == 'translate':
            if len(loose_lines) >= 4:
                cand = {'lan': s.get('lan') or '', 'lan_doc': s.get('lan_doc') or '', 'ai_type': 1,
                        'lines': loose_lines, 'loose': not music_lines}
                if best is None or len(cand['lines']) > len(best['lines']):
                    best = cand
        else:
            if len(music_lines) >= 4:
                cand = {'lan': s.get('lan') or '', 'lan_doc': s.get('lan_doc') or '', 'ai_type': s.get('ai_type') or 0,
                        'is_ai': is_ai, 'lines': music_lines, 'loose': False}
            elif len(loose_lines) >= 4:
                cand = {'lan': s.get('lan') or '', 'lan_doc': s.get('lan_doc') or '', 'ai_type': s.get('ai_type') or 0,
                        'is_ai': is_ai, 'lines': loose_lines, 'loose': True}
            else:
                continue
            if best is None or (not cand.get('is_ai') and best.get('is_ai')) or (cand.get('is_ai') == best.get('is_ai') and len(cand['lines']) > len(best['lines'])):
                best = cand
    return best


# ----------------------------------------------------------------------------
# 网易云音乐（公开搜索 + LRC）
# ----------------------------------------------------------------------------
_NE_HEADERS = {
    'User-Agent': UA,
    'Referer': 'https://music.163.com/',
    'Accept': '*/*',
}


def _get_json(url, timeout=12):
    req = urllib.request.Request(url, headers=_NE_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw.decode('utf-8', 'replace'))


_NE_SEARCH_CACHE = {}
_NE_LYRIC_CACHE = {}
_NE_CACHE_LOCK = threading.Lock()


def ne_search(q, limit=8, stype=1):
    qn = (q or '').strip()
    ck = (qn.lower(), int(limit), int(stype or 1))
    now = time.time()
    with _NE_CACHE_LOCK:
        hit = _NE_SEARCH_CACHE.get(ck)
        if hit and now - hit[0] < 900:
            return [dict(x) for x in hit[1]]
    songs = []
    st = int(stype or 1)
    for ep in ('https://music.163.com/api/cloudsearch/pc?s=%s&type=%d&limit=%d&offset=0',
               'https://music.163.com/api/search/get/web?s=%s&type=%d&limit=%d&offset=0'):
        url = ep % (urllib.parse.quote(qn), st, limit)
        try:
            j = _get_json(url)
        except Exception:
            continue
        songs = ((j.get('result') or {}).get('songs')) or []
        if songs:
            # cloudsearch/pc 返回字段为 ar/dt，统一成旧接口的 artists/duration 结构
            for s in songs:
                if not isinstance(s, dict):
                    continue
                if not s.get('artists') and s.get('ar'):
                    s['artists'] = s.get('ar')
                if not s.get('duration') and s.get('dt'):
                    s['duration'] = s.get('dt')
            break
    if not songs:
        with _NE_CACHE_LOCK:
            hit = _NE_SEARCH_CACHE.get(ck)
            if hit:
                return [dict(x) for x in hit[1]]
        return []
    if songs:
        with _NE_CACHE_LOCK:
            _NE_SEARCH_CACHE[ck] = (now, songs)
            if len(_NE_SEARCH_CACHE) > 200:
                for k, _ in sorted(_NE_SEARCH_CACHE.items(), key=lambda kv: kv[1][0])[:40]:
                    _NE_SEARCH_CACHE.pop(k, None)
    return songs


_TS_RE = re.compile(r'\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]')


def parse_lrc(text):
    text = text or ''
    offset = 0.0
    m = re.search(r'\[offset:\s*([+-]?\d+)\s*\]', text, re.I)
    if m:
        try:
            offset = float(m.group(1)) / 1000.0
        except Exception:
            offset = 0.0
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if re.match(r'^\[(ti|ar|al|by|offset|re|ve|length|au|kana|hash|sign|qq|total)\s*:', line, re.I):
            continue
        tags = _TS_RE.findall(line)
        if not tags:
            continue
        content = _TS_RE.sub('', line).strip()
        if not content:
            continue
        for mm, ss, frac in tags:
            t = int(mm) * 60 + int(ss)
            if frac:
                t += int(frac) / (10 ** len(frac))
            t = max(0.0, round(t - offset, 2))
            out.append([t, content])
    out.sort(key=lambda x: x[0])
    # 相同时间/相邻重复行去重
    ded = []
    for t, c in out:
        if ded and abs(ded[-1][0] - t) < 0.01 and ded[-1][1] == c:
            continue
        ded.append([t, c])
    return ded


def ne_lyric(song_id):
    ck = str(song_id)
    now = time.time()
    with _NE_CACHE_LOCK:
        hit = _NE_LYRIC_CACHE.get(ck)
        if hit and now - hit[0] < 1800:
            return hit[1]
    url = 'https://music.163.com/api/song/lyric?id=%s&lv=1&kv=1&tv=-1' % song_id
    try:
        j = _get_json(url)
    except Exception as e:
        app.log('ne lyric failed:', repr(e)[:100])
        with _NE_CACHE_LOCK:
            hit = _NE_LYRIC_CACHE.get(ck)
            if hit:
                return hit[1]
        return ''
    txt = (((j.get('lrc') or {}).get('lyric')) or '')
    if txt:
        with _NE_CACHE_LOCK:
            _NE_LYRIC_CACHE[ck] = (now, txt)
            if len(_NE_LYRIC_CACHE) > 500:
                for k, _ in sorted(_NE_LYRIC_CACHE.items(), key=lambda kv: kv[1][0])[:80]:
                    _NE_LYRIC_CACHE.pop(k, None)
    return txt


# ----------------------------------------------------------------------------
# 匹配打分
# ----------------------------------------------------------------------------
def _strip_accents(s):
    """去除拉丁字母组合重音符号（西/葡语 canción/cancion、corazón/corazon 归一），保留其它文字。"""
    return ''.join(ch for ch in unicodedata.normalize('NFKD', s or '')
                   if not unicodedata.combining(ch))


def _norm(s):
    raw = str(s or '')
    had_umlaut = ('ü' in raw.lower() or 'Ü' in raw)
    s = unicodedata.normalize('NFKC', raw).lower()
    s = s.replace('ß', 'ss').replace('ø', 'o').replace('ł', 'l').replace('đ', 'd')
    s = _strip_accents(s)
    _, t2s = _s2t_maps()
    if t2s:
        s = ''.join(t2s.get(ch, ch) for ch in s)
    # 仅当原文真实含德语变音符 ü（如 süße -> suesse）时才折叠 ue；严禁全局 'ue'->'u' 破坏西语 que/bueno/nuestra！
    if had_umlaut:
        s = s.replace('ue', 'u')
    return re.sub(r'[^\w]', '', s).replace('_', '')


def _sim_ratio(nn, qn):
    if not nn or not qn:
        return 0.0
    if nn == qn:
        return 1.0
    if nn in qn or qn in nn:
        shorter = min(len(nn), len(qn))
        longer = max(len(nn), len(qn))
        sh_str = nn if len(nn) <= len(qn) else qn
        sh_has_cjk = bool(re.search(r'[぀-ヿ一-鿿가-힯]', sh_str))
        # 单个拉丁单词（如歌手名 hanser）嵌在长串里不应算高歌名相似；CJK 歌名片段（甘き死よ 等）可放宽
        if shorter >= 3 and (sh_has_cjk or shorter / max(1, longer) >= 0.62):
            if shorter / max(1, longer) >= 0.38:
                return min(0.98, 0.84 + 0.14 * (shorter / max(1, longer)))
        return 0.35 if (shorter >= 3 and sh_has_cjk) else 0.24
    r1 = difflib.SequenceMatcher(None, nn, qn).ratio()
    m = difflib.SequenceMatcher(None, nn, qn).find_longest_match(0, len(nn), 0, len(qn)).size
    r2 = 2.0 * m / (len(nn) + len(qn))
    return max(r1, r2 * 0.95)


def _song_base_name(name):
    """剥离歌名尾部的括号说明（feat./Remix/原唱/Live 等），只留主歌名用于文本相似度，避免括号里的歌手名骗分。"""
    s = unicodedata.normalize('NFKC', name or '').strip()
    s2 = re.sub(r'\s*[\(（\[][^\)）\]]*[\)）\]]\s*$', '', s).strip()
    s2 = re.sub(r'\s+[\(（][^\)）]*feat[^\)]*[\)）].*$', '', s, flags=re.I).strip() if s2 == s else s2
    return s2 or s


def _artist_match_info(song, item, queries=None):
    artists = [((a.get('name') or '').strip()) for a in (song.get('artists') or []) if isinstance(a, dict)]
    alias_names = []
    for a in (song.get('artists') or []):
        if isinstance(a, dict):
            for x in list(a.get('tns') or []) + list(a.get('alia') or []):
                if x:
                    alias_names.append(str(x).strip())
    title_n = _norm(item.get('title') or '')
    up_n = _norm(item.get('upper') or '')
    q_norms = [_norm(q) for q in (queries or []) if _norm(q)]
    best = 0
    for a in list(artists) + alias_names:
        al = _norm(a)
        if not al:
            continue
        first = _norm(re.split(r'[\s/、,，]+', a)[0]) if a else ''
        key = al if len(al) >= 3 else first
        if key and (key in title_n or al in title_n):
            best = max(best, 20)
        elif first and len(first) >= 4 and first in title_n:
            best = max(best, 16)
        elif key and (key in up_n or al in up_n):
            best = max(best, 10)
        # 角色名翻唱：歌名左侧角色提示（如「高松灯/高松燈」）出现在歌手名里
        if len(key) >= 2 and key[:2] in title_n and len(a) <= 8 and key in title_n:
            best = max(best, 14)
        # 查询词（含标题候选与前排标签）直接命中歌手名：仅取前 4 个查询，避免尾部歌手标签给该歌手所有歌 +44
        for qn in q_norms[:4]:
            if qn == al or (len(al) >= 3 and len(qn) >= 4 and (qn in al or al in qn)):
                best = max(best, 36 if qn != al else 44)
                break
    return best, artists



# ----------------------------------------------------------------------------
# 语种偏好：标题/标签以日文假名为主 → 优先日文歌词；英文歌名 → 优先英文；中文 → 优先中文
# ----------------------------------------------------------------------------
def _looks_romance_lang_text(text):
    """返回 'es' / 'pt' / ''（保守判定西语/葡语拉丁文本，避免把普通英文误判成西语）。"""
    s = str(text or '').lower()
    if not s or re.search(r'[\u4e00-\u9fff\u3040-\u30ff]', s):
        return ''
    words = re.findall(r'[a-záéíóúüñçãõàêô]+', s)
    if not words:
        return ''
    wset = set(words)
    en_fn = len(wset & {'the', 'and', 'you', 'that', 'with', 'this', 'from', 'have', 'are', 'for', 'your'})
    pt_strong = {'não', 'nao', 'você', 'voce', 'coração', 'coracao', 'saudade', 'então', 'entao', 'estão', 'estao', 'pela', 'pelo'}
    pt_hits = len(wset & pt_strong)
    if pt_hits >= 2 or (pt_hits >= 1 and re.search(r'[ãõç]', s) and en_fn == 0):
        return 'pt'
    es_strong = {'que', 'por', 'para', 'una', 'está', 'estoy', 'corazón', 'corazon', 'porque', 'cuando',
                 'quiero', 'nada', 'pero', 'como', 'más', 'tus', 'mi', 'amor'}
    es_hits = len(wset & es_strong)
    if (es_hits >= 3 and en_fn <= 1) or (es_hits >= 2 and re.search(r'[ñ¿¡]', s) and en_fn == 0):
        return 'es'
    return ''


def _title_lang_hint(item):
    """标题语种版本意图：'en'（明确英文版）/'ja'（明确日文版或标题假名）/'zh'（中文歌名无日文标记）/'latin'/'other'。"""
    it = item if isinstance(item, dict) else {}
    title = str(it.get('main_title') or it.get('title') or '')
    part = str(it.get('part') or '') if it.get('page', 1) not in (None, 1, '1') else ''
    blob = (title + ' ' + part).strip()
    if re.search(r'英文版|英文歌词|英语版|英语歌词|英文翻唱|英语翻唱|english\s*ver|english\s*version|\benglish\b', blob, re.I):
        return 'en'
    if re.search(r'日文版|日语版|日翻|日文填词|日语填词|日文翻唱|日语翻唱|japanese\s*ver|japanese\s*version', blob, re.I):
        return 'ja'
    if re.search(r'[\u3040-\u30ff]', title):
        return 'ja'
    # W111-V6：先剥离【B站最高音质/纯享/字幕版】等宣传方括号，避免宣传汉字把拉丁歌名误判成中文标题
    clean_t = re.sub(r'【[^【】]*(?:音质|纯享|字幕|无损|高清|现场|完整版|官方|歌词版|MV|音乐视频)[^【】]*】',
                     ' ', title, flags=re.I)
    han = len(re.findall(r'[\u4e00-\u9fff]', clean_t))
    lat_n = len(re.findall(r'[A-Za-z]', clean_t))
    # 拉丁艺人前缀 + 少量汉字歌名（如「YOASOBI 怪物 (Monster)」）多为日文汉字歌名；明确中文翻唱/版本除外
    if 1 <= han <= 4 and lat_n >= 5 and not re.search(r'中文版|中文翻唱|中文填词|中文|国语|粤语|普通话', clean_t) \
            and (re.match(r'^\s*[A-Za-z][A-Za-z0-9.\-]*(?:\s+[A-Za-z0-9.\-]+){0,3}\s+[\u4e00-\u9fff]', clean_t)
                 or re.search(r'Official', clean_t, re.I)):
        return 'ja'
    if han >= 2:
        return 'zh'
    if len(re.findall(r'[A-Za-z]', title)) >= 3:
        return 'latin'
    return 'other'


def _lang_of_text(t):
    t = t or ''
    kana = len(re.findall(r'[\u3040-\u30ff]', t))
    han = len(re.findall(r'[\u4e00-\u9fff]', t))
    lat = len(re.findall(r'[A-Za-z]', t)) + len(re.findall(r'[À-ɏ]', t))
    if kana >= 2 and kana + han >= 3:
        return 'ja'
    if han >= 2 and kana == 0 and (lat < 4 or han >= 4):
        return 'zh'
    if kana >= 1 and han == 0:
        return 'ja'
    rom = _looks_romance_lang_text(t)
    if rom:
        return rom
    if lat >= 3 and kana == 0 and han == 0:
        return 'en'
    if kana >= 1:
        return 'ja'
    return ''


def _item_langs(item):
    """返回该曲目的偏好语种列表（第一个最优先）。中文短歌名（精卫/剑心）不被 anime 标签带偏成日文。"""
    title = str((item or {}).get('title') or '')
    main_t = str((item or {}).get('main_title') or '')
    try:
        tags = ' '.join(_video_tags(item) or []) if (item or {}).get('bvid') else ''
    except Exception:
        tags = ''
    order = []
    blob = title + ' ' + tags
    hint = _title_lang_hint(item)
    if hint == 'zh':
        order.append('zh')
    elif hint == 'en':
        order.append('en')
    elif hint == 'ja':
        order.append('ja')
    # 明确标注日语/日文（标题无中文字时允许标签日语强特征；anime 泛标签不抢中文歌名）
    if 'ja' not in order and re.search(r'日语|日語|日文|japanese|j-pop|jpop|j-\.?pop|演歌', blob, re.I):
        order.append('ja')
    if 'zh' not in order and re.search(r'中文|国语|华语|普通话|mandarin|中文歌|华语歌', blob, re.I):
        order.append('zh')
    if 'en' not in order and re.search(r'英语|英文|english|英文歌', blob, re.I):
        order.append('en')
    if not order and hint != 'latin':
        # W111-V6：纯拉丁标题 hint='latin' 时拉丁字母拼写不等于英文歌（也可能是日语罗马音），不武断偏袒英文翻唱
        t_lang = _lang_of_text(title) or _lang_of_text(main_t)
        if t_lang:
            order.append(t_lang)
    if not order:
        order.append('')
    return order


def _lang_of_lines(lines):
    txt = ' '.join(str(x[1] or '') for x in (lines or [])[:40] if isinstance(x, (list, tuple)) and len(x) >= 2)
    return _lang_of_text(txt)


def _is_kana_dominant_lines(lines):
    txt = ' '.join(str(x[1] or '') for x in (lines or [])[:60] if isinstance(x, (list, tuple)) and len(x) >= 2)
    kana = len(re.findall(r'[\u3040-\u30ff]', txt))
    han = len(re.findall(r'[\u4e00-\u9fff]', txt))
    return kana >= 10 and kana > max(4, han * 0.55)


def _is_zh_dominant_lines(lines):
    txt = ' '.join(str(x[1] or '') for x in (lines or [])[:60] if isinstance(x, (list, tuple)) and len(x) >= 2)
    kana = len(re.findall(r'[\u3040-\u30ff]', txt))
    han = len(re.findall(r'[\u4e00-\u9fff]', txt))
    lat = len(re.findall(r'[A-Za-z]', txt))
    return han >= 12 and kana <= 2 and han >= max(8, lat * 0.6)


def _looks_romaji_lines(lines):
    """保守识别纯拉丁字母的日语罗马音歌词（避免罗马音被 _lang_of_text 误判为英文原词）。

    条件：无假名/汉字、拉丁词数足够；英文功能词占比 <10%（排除真实英文）；
    且罗马音高特征词尾（-ku/-ru/-tsu/-shite/-nai 等）或常见罗马音词占比 >=18%。
    """
    try:
        txt = ' '.join(str(x[1] or '') for x in (lines or [])[:40] if isinstance(x, (list, tuple)) and len(x) >= 2)
        if not txt or re.search(r'[\u3040-\u30ff\u4e00-\u9fff]', txt):
            return False
        words = [w.lower() for w in re.findall(r"[a-zA-Z']+", txt) if len(w) >= 2]
        if len(words) < 18:
            return False
        en_fn = {'the', 'and', 'you', 'that', 'with', 'this', 'from', 'have', 'are', 'for', 'your',
                 'is', 'of', 'to', 'in', 'it', 'my', 'we', 'what', 'not', 'i', 'me', 'be', 'on'}
        en_n = sum(1 for w in words if w in en_fn)
        if en_n / float(len(words)) >= 0.10:
            return False
        suf_re = re.compile(r'(?:[a-z]{3,}(?:ku|ru|tsu)|shite|masu|desu|nai)$')
        part_re = re.compile(r'^(?:wa|ga|no|ni|mo|kara|made|yori|hodo|dake|kana|ka)$')
        hits = sum(1 for w in words if suf_re.search(w) or part_re.search(w))
        return hits >= max(10, int(len(words) * 0.20))
    except Exception:
        return False


def _lang_bonus(item, lines, song_lang='', named_title=False):
    """返回该歌词语种与曲目偏好语种的加分/扣分（英文版强偏好英文原词，中文歌名保护中文原词）。

    W91：named_title=True 表示标题整词点名了该候选的拉丁歌名（中文句子≠中文歌），中文歌名保护不再按假名词扣分。
    """
    want = _item_langs(item)
    w = want[0] if want else ''
    got = _lang_of_text(song_lang) if song_lang else ''
    if not got:
        got = _lang_of_lines(lines)
    is_rom = False
    try:
        is_rom = _looks_romaji_lines(lines)
    except Exception:
        is_rom = False
    if is_rom and not song_lang:
        got = 'ja'
    hint = _title_lang_hint(item)
    if not w:
        # W111-V6：无明确语种偏好（如纯拉丁标题）时不偏袒英文翻唱、不罚日/英原词，但罗马音不优于正式原词
        return -4.0 if is_rom else 0.0
    if hint == 'en':
        if _is_zh_dominant_lines(lines):
            return -45.0
        if is_rom:
            return -6.0
        if got == 'en' or not _is_kana_dominant_lines(lines):
            return 16.0
    if hint == 'zh':
        if named_title:
            if is_rom:
                return 3.0
            return 8.0 if got == 'ja' else (12.0 if got == 'zh' else 0.0)
        if is_rom:
            return -36.0
        if _is_kana_dominant_lines(lines):
            return -30.0
        if got == 'zh':
            return 12.0
    if not got:
        return 0.0
    if is_rom:
        return 3.0 if got == 'ja' else -3.0
    if got == w:
        return 8.0
    if got == 'en' and w == 'ja':
        return -3.0
    if got == 'zh' and w == 'ja':
        return -6.0
    if got == 'ja' and w == 'zh':
        return -18.0
    if got == 'zh' and w == 'en':
        return -20.0
    return -3.0

def _score(song, item, cand, queries=None):
    name = song.get('name') or ''
    qs = ([cand] if cand else []) + list(queries or [])
    base_name = _song_base_name(name)
    base_nns = [_norm(seg) for seg in ([base_name] + re.split(r'[/／|]', base_name)) if _norm(seg)]
    base_nn = _norm(base_name) or _norm(name)
    # 歌名相似度只对「实际搜到它的查询 cand + 前 3 个核心标题候选」打分，不让尾部标签/组合词拉高无关歌名
    # W16-L：剔除 AI 声线/括号歌手标签/UP 主等仅歌手查询后再算歌名相似度（防「繁星，黯夜 feat.星尘Infinity」类错歌骗分）
    # W36：只有来自标题核心查询（前 3 位）或查询词确实出现在标题/分P里的 cand 才参与「自己搜自己=满分」；
    # 视频标签类查询（如「罗斯福」「怀旧」）搜到的同名歌不得靠 cand 自比直接拿 56 分歌名相似。
    _it_text = _norm(str((item or {}).get('title') or '') + ' ' + str((item or {}).get('part') or '') + ' ' + str((item or {}).get('main_title') or ''))
    _cand_n = _norm(cand) if cand else ''
    _cand_ok = bool(cand) and ((cand in list(queries or [])[:3]) or (len(_cand_n) >= 2 and _cand_n in _it_text))
    core_qs = _core_name_queries(item, cand=(cand if _cand_ok else None), queries=queries)
    raw_ns = max([_sim_ratio(bn, _norm(q)) * 56 for bn in base_nns for q in core_qs if _norm(q)] + [0])
    ns = raw_ns
    # 参考网易云别名（alias/alia，含中文译名）与译名 tns，避免中文歌名搜不到韩文/日文原名歌曲
    alt_names = list(song.get('alias') or song.get('alia') or []) + list(song.get('tns') or [])
    for an in alt_names:
        an_s = str(an or '').strip()
        # 跳过「摇滚版/现场版」等版本说明性别名（很多无关翻唱歌曲都挂着同名版本别名，不能当歌名命中）
        if re.search(r'版$', an_s) or an_s in ('摇滚', '现场', 'live', 'Live', '翻唱', '纯音乐'):
            continue
        an_n = _norm(an_s)
        if len(an_n) < 2:
            continue
        for qi, q in enumerate(core_qs[:5]):
            qn = _norm(q)
            if qn and not qn.endswith('版'):
                r = _sim_ratio(an_n, qn) * (56 * 0.92)
                if qi >= 4:
                    r = min(26.0, r)
                ns = max(ns, r)
                # 别名命中同样代表歌名真实相关（供 name_ns 门槛与歌手加分判断）
                if r > raw_ns:
                    raw_ns = r
    # 搜索引擎靠前命中（每查询前 3 名）先验加权仅在歌名/别名有一定相关度时生效，防止无关查询硬捞前排
    rk = song.get('_rk')
    if rk is not None and rk < 3 and ns >= 18:
        ns += [13, 9, 6][rk]
    sc = ns
    if _norm(name) in ('合集', '串烧', '完整版', '纯享', '歌曲', '纯音乐'):
        sc -= 60.0   # 歌名恰好叫「合集/串烧」等泛词的候选重罚，防止合集标题搜到名为「合集」的无关歌
    dur = float(song.get('duration') or 0) / 1000.0
    itd = _it_dur(item)
    if itd and dur:
        d = abs(dur - itd)
        if d <= 3:
            sc += 25
        elif d <= 8:
            sc += 16
        elif d <= 15:
            sc += 8
        elif d <= 35:
            sc += 2
        elif d <= 70:
            sc -= 5
        else:
            sc -= 10
    am, _artists = _artist_match_info(song, item, ([cand] if cand else []) + list(queries or [])[:3])
    # 歌手匹配只在歌名本身也相关时才全额加分；否则标签里的歌手名会把 feat. 了该歌手的无关歌抬到高分
    sc += am if raw_ns >= 25 else min(am, 8.0)
    # 不按「歌名/歌手名文字语种」加减分（拉丁歌名《Komm, süsser Tod》原唱就是英文，与假名副标题无关）；
    # 实际歌词文本语种只在择优 rank 中作为小权重决胜项计算一次。
    # 伴奏/纯音乐对想找人声歌词的用户要重罚（除非标题本来就要伴奏）
    n_low = (name or '').lower()
    it_low = (item.get('title') or '').lower()
    if re.search(r'伴奏|纯音乐|instrumental', n_low) and not re.search(r'伴奏|纯音乐|instrumental', it_low):
        sc -= 35
    if re.search(r'铃声|片段|串烧', n_low) and not re.search(r'铃声|片段', it_low):
        sc -= 18
    if _OTHER_VER_RE.search(song.get('name') or '') and not _OTHER_VER_OK_RE.search(item.get('title') or ''):
        # 明确标了「粤语翻唱/中文填词/古筝版」的版本，若用户标题并未指定该语种版本，降权避免顶掉原曲 LRC
        sc -= 28
    song['name_ns'] = round(raw_ns, 1)
    return sc


def _ne_real_lines(lines):
    out = []
    for x in (lines or []):
        t, c = x[0], str(x[1] or '').strip()
        if not c or _CREDIT_LINE_RE.match(c) or _is_credit_line(c):
            continue
        if _BRACKET_META_LINE_RE.match(c):
            continue
        if re.fullmatch(r'(纯音乐|请欣赏|此歌曲为没有填词的纯音乐[，,]?请欣赏|\[?\s*(音乐|前奏|间奏|尾奏|音乐声)\s*\]?)', c):
            continue
        out.append([round(float(t), 2), c])
    return out


def _asr_text_lines(item):
    """读取当前曲目已有的本机识别结果行 [(t, text), ...]，用于候选歌词文本核对/偏移定位。
    纯音乐/无人声曲目不参考 Whisper 幻觉文本，避免幻觉词否决真实在线歌词。"""
    if _is_instrumental_like(item) and not _is_karaoke_bgm(item):
        return []
    key = item.get('key') or item.get('bvid') or ''
    if not key:
        return []
    # W16-L：本机听写可能只落在 linewise_asr/local_asr（逐句打轴）或 bcut（平台云字幕），
    # 不能只看旧 .asr.json，否则语种/内容核验拿不到音频证据。按可信度依次取第一份非退化结果。
    out = []
    for suf in ('.asr.json', '.linewise_asr.json', '.local_asr.json', '.bcut.json'):
        p = os.path.join(LYRIC_DIR, _safe_key(key) + suf)
        try:
            with open(p, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            continue
        cur = []
        for x in (data.get('lines') or []):
            if not isinstance(x, (list, tuple)) or len(x) < 2:
                continue
            try:
                t = float(x[0])
            except Exception:
                continue
            txt = str(x[1] or '').strip()
            plain = re.sub(r'[\s\W_]+', '', txt)
            if len(plain) < 4:
                continue
            if _MUSIC_ONLY_RE.match(txt) or re.fullmatch(r'(?i)bgm|music|纯音乐|音乐|前奏|间奏|尾奏', txt):
                continue
            cur.append((t, txt))
        if len(cur) >= 4 and not _is_degenerate_asr_lines(cur):
            return cur
        if cur and not out:
            out = cur
    if _is_degenerate_asr_lines(out):
        return []
    return out


def _is_degenerate_asr_lines(lines):
    """识别 Whisper 幻觉循环（如连续几十句 'You' / 'I don't know...'），这类结果不可用于歌词或文本核对。"""
    texts = [_norm(x[1] if isinstance(x, (list, tuple)) else str(x)) for x in (lines or [])]
    texts = [t for t in texts if t]
    n = len(texts)
    if n < 6:
        return False
    from collections import Counter
    top1 = Counter(texts).most_common(1)[0][1]
    uniq = len(set(texts)) / float(n)
    return (top1 / float(n)) > 0.28 or uniq < 0.42


def _text_tokens(s):
    t2s = _s2t_maps()[1]
    raw = _strip_accents(''.join(t2s.get(ch, ch) for ch in (s or ''))).lower()
    toks = set()
    if not raw:
        return toks
    # 西/葡/英等拉丁语先按词边界提取单词 token，避免去空格后整句黏成一个长 token
    for w in re.findall(r'[a-z]{2,}', raw):
        toks.add('w:' + w)
    compact = re.sub(r'[\s\W_]+', '', raw)
    for i in range(len(compact) - 1):
        toks.add(compact[i:i + 2])
    return toks


def _text_sim(a, b):
    A, B = _text_tokens(a), _text_tokens(b)
    if not A or not B:
        return 0.0
    inter = len(A & B)
    dice = 2.0 * inter / (len(A) + len(B))
    small, large = (len(A), len(B)) if len(A) <= len(B) else (len(B), len(A))
    cont = inter / max(1, small)
    # W38: 旧分母固定 min(A,B)：一短一长的文本比较里，短文本被长文本整体包含就 cont=1.0（0.82 分），
    # 无关长歌词只要顺带含一个短句碎片就能刷高相似。长度悬殊(>=2.5x)且短边不是极小串(>=4 token)时按长度比衰减；
    # 同尺度歌词行/歌名短串比较完全不受影响。
    if small >= 4 and large >= small * 2.5:
        cont = cont * (small / float(large)) / 0.4
    return max(dice, cont * 0.82)


_LATIN_FUNC_WORDS = frozenset((
    'a', 'an', 'the', 'and', 'or', 'but', 'if', 'so', 'to', 'of', 'in', 'on', 'at', 'by', 'for', 'from', 'with',
    'as', 'is', 'am', 'are', 'was', 'were', 'be', 'been', 'being', 'do', 'does', 'did', 'done', 'have', 'has',
    'had', 'will', 'would', 'can', 'could', 'shall', 'should', 'may', 'might', 'must', 'i', 'me', 'my', 'mine',
    'you', 'your', 'yours', 'he', 'him', 'his', 'she', 'her', 'hers', 'it', 'its', 'we', 'us', 'our', 'they',
    'them', 'their', 'this', 'that', 'these', 'those', 'there', 'here', 'not', 'no', 'yes', 'oh', 'ah', 'yeah',
    'la', 'el', 'los', 'las', 'de', 'del', 'que', 'en', 'un', 'una', 'y', 'o', 'a', 'con', 'por', 'para', 'se',
    'me', 'te', 'lo', 'mi', 'tu', 'su', 'es', 'son', 'al', 'como', 'pero', 'si', 'mas', 'muy', 'yo', 'tu', 'el',
))
_CJK_ANY_RE = re.compile(r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]')


def _latin_lyric_content_words(s):
    """拉丁文本（英文/西语等）实词集合：去变音符、小写、去虚词与单字母词；含 CJK/假名则返回 None。"""
    raw = str(s or '')
    if not raw or _CJK_ANY_RE.search(raw):
        return None
    t = _strip_accents(raw.lower())
    ws = re.findall(r'[a-z]{2,}', t)
    if not ws:
        return None
    out = set(w for w in ws if w not in _LATIN_FUNC_WORDS)
    return out or None


def _asr_line_sim(asr_txt, lyric_txt):
    """本机识别句 vs 候选歌词句的相似度（ASR 内容核验专用）。
    拉丁文本改用「去虚词后的实词重合度」封顶：英文流行歌词共享 the/in/to/you 等虚词与常见双字母，
    旧字符二元组相似度对无关英文歌也能刷到 0.3 左右，导致错配英文翻唱压过真正原词。"""
    v = _text_sim(asr_txt, lyric_txt)
    c1 = _latin_lyric_content_words(asr_txt)
    if c1 is None:
        return v
    c2 = _latin_lyric_content_words(lyric_txt)
    if not c2:
        return 0.0
    inter = len(c1 & c2)
    if not inter:
        return 0.0
    dice = 2.0 * inter / (len(c1) + len(c2))
    cont = inter / float(min(len(c1), len(c2)))
    return min(v, max(dice, cont * 0.82))


def _asr_match_info(lines, asr_lines):
    """歌词文本与本机识别文本比对：返回 (命中比例, 平均相似度, 偏移中位数或 None)。"""
    if not lines or not asr_lines:
        return 0.0, 0.0, None
    hits = 0
    sims = []
    offsets = []
    for t, txt in asr_lines:
        best, best_t = 0.0, None
        for x in lines:
            v = _asr_line_sim(txt, x[1])
            if v > best:
                best, best_t = v, float(x[0])
        sims.append(best)
        if best >= 0.28:
            hits += 1
            if best_t is not None:
                offsets.append(t - best_t)
    ratio = hits / max(1, len(asr_lines))
    avg = sum(sims) / max(1, len(sims))
    off = None
    if offsets:
        offsets.sort()
        med = offsets[len(offsets) // 2]
        near = [o for o in offsets if abs(o - med) <= 1.6]
        off = round(sum(near) / len(near), 2) if near else round(med, 2)
    return ratio, avg, off


def asr_timeline_check(lines, asr_rows, dur=0.0, min_sim=0.34, min_pairs=4,
                       tol=2.5, consistent_ratio=0.6, drift_tol=3.0):
    """W63 纯函数：用本曲缓存 ASR 行的真实人声时间戳校验 LRC 候选时间轴（错版/错轴检测 + 整体偏移校正）。

    背景：官方曲库对同一歌名会返回多个版本（女版/cover/不同编曲），文本相同但编曲顺序/段落不同，
    仅靠文本相似度无法识别（例：BV1Uv4y1g7Vr『回马枪』选了网易云「女版-浅影阿」22 句，
    与本机 ASR 人声时间轴一致率仅 33%、偏移中位 +24s → 错版错轴）。
    本函数只读缓存 ASR 行（不触发识别），返回 dict：
      checked       是否具备足够匹配对（>= min_pairs）
      pairs         文本匹配上的句对数；inliers 落在偏移中位数 ±tol 内的句对数
      offset_median (asr_t - lrc_t) 中位数（>0 表示 LRC 偏早，需整体后移）
      mad           偏移离散度（中位绝对偏差）
      inlier_ratio  一致对占比（同一编曲/同一版本应接近 1；错版/不同编曲会很低）
      consistent    偏移一致（可用整体平移修正）
      bad           判为错版/错轴（偏移不一致 且 偏移过大或离散）
      shift_used    需要并已给出整体平移量（秒，加到 LRC 时间上；仅一致且 |偏移|>2.5s 时给出）
      shifts        平移后的 lines（保留每行其它字段）
      reason / shift_note  人类可读原因 / 校正说明
    """
    out = {'checked': False, 'pairs': 0, 'inliers': 0, 'offset_median': 0.0, 'mad': 0.0,
           'inlier_ratio': 0.0, 'consistent': False, 'bad': False, 'shift_used': None,
           'shifts': None, 'reason': '', 'shift_note': ''}
    lrc = []
    for x in (lines or []):
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            try:
                t = float(x[0])
            except Exception:
                continue
            txt = str(x[1] or '').strip()
            if txt:
                lrc.append((t, txt, x))
    if len(lrc) < 4:
        return out
    pairs = []
    for r in (asr_rows or []):
        if isinstance(r, (list, tuple)) and len(r) >= 2:
            try:
                at = float(r[0])
            except Exception:
                continue
            atxt = str(r[1] or '').strip()
        elif isinstance(r, dict):
            try:
                at = float(r.get('t', r.get('start', 0.0)))
            except Exception:
                continue
            atxt = str(r.get('text', r.get('txt', '')) or '').strip()
        else:
            continue
        if not atxt or at < 0:
            continue
        try:
            if _is_stock_asr_line(atxt):
                continue
        except Exception:
            pass
        best, best_t = 0.0, None
        for (lt, ltxt, _raw) in lrc:
            v = _asr_line_sim(atxt, ltxt)
            if v > best:
                best, best_t = v, lt
        if best >= min_sim and best_t is not None:
            pairs.append((at, best_t, best))
    n = len(pairs)
    out['pairs'] = n
    if n < int(min_pairs):
        return out
    offs = [at - lt for (at, lt, _s) in pairs]
    srt = sorted(offs)
    med = srt[n // 2] if n % 2 else 0.5 * (srt[n // 2 - 1] + srt[n // 2])
    srt_mad = sorted(abs(o - med) for o in offs)
    mad = srt_mad[n // 2] if n % 2 else 0.5 * (srt_mad[n // 2 - 1] + srt_mad[n // 2])
    inl = sum(1 for o in offs if abs(o - med) <= tol)
    ir = inl / float(n)
    out.update({'checked': True, 'inliers': inl, 'offset_median': round(med, 2),
                'mad': round(mad, 2), 'inlier_ratio': round(ir, 3)})
    consistent = (ir >= float(consistent_ratio)) and (mad <= max(float(drift_tol), tol))
    out['consistent'] = bool(consistent)
    if consistent:
        if abs(med) > 2.5:
            dur_f = float(dur or 0.0)
            if dur_f > 0 and abs(med) > dur_f * 0.45:
                out['bad'] = True
                out['reason'] = ('与本曲本机 ASR 时间轴整体偏移 %.1fs 过大（>45%% 时长），疑似错版/错轴' % med)
                return out
            shifts = []
            for (lt, ltxt, raw) in lrc:
                nt = round(max(0.0, lt + med), 2)
                if isinstance(raw, (list, tuple)):
                    row = list(raw)
                    row[0] = nt
                else:
                    row = [nt, ltxt]
                shifts.append(row)
            shifts.sort(key=lambda z: float(z[0]))
            out['shift_used'] = round(med, 2)
            out['shifts'] = shifts
            out['shift_note'] = ('已按本曲本机 ASR 时间轴整体平移 %+.2fs（同一编曲，仅校正时间轴，原词未改）' % med)
        return out
    # 不一致：不同编曲 / 女版 / cover 错版 / 严重错轴
    dur_f = float(dur or 0.0)
    big = (abs(med) > max(6.0, dur_f * 0.08)) if dur_f > 0 else (abs(med) > 6.0)
    if big or ir < 0.40:
        out['bad'] = True
        out['reason'] = ('与本曲本机 ASR 时间轴不一致（匹配 %d 句、偏移中位 %+.1fs、一致率 %.0f%%、离散 %.1fs），'
                         '疑似女版/cover/不同编曲的错版歌词' % (n, med, ir * 100.0, mad))
    return out


_CYR_SCRIPT_RE = re.compile(r'[\u0400-\u04ff]')


def _script_counts_text(t):
    s = str(t or '')
    kana = len(re.findall(r'[\u3040-\u30ff]', s))
    han = len(re.findall(r'[\u4e00-\u9fff]', s))
    lat = len(re.findall(r'[A-Za-z]', s))
    cyr = len(_CYR_SCRIPT_RE.findall(s))
    return kana, han, lat, cyr


_LATIN_NON_EN_ASR_LANGS = {
    'ru', 'ko', 'es', 'pt', 'fr', 'de', 'it', 'nl', 'pl', 'tr', 'vi', 'sv',
    'no', 'da', 'fi', 'id', 'ro', 'cs', 'sk', 'hu', 'el', 'uk', 'ar', 'hi', 'th',
}
_ASR_LOG_P_CACHE = {'mtime': 0.0, 'map': {}}


def _asr_log_lang_prob(key):
    """只读解析本机 asr.log 末尾 pass1 的 language_probability（p 值未写进 .asr.json，日志里有真实置信度）。"""
    if not key:
        return None
    try:
        lp = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'asr.log')
        st = os.stat(lp)
        if _ASR_LOG_P_CACHE['mtime'] != st.st_mtime:
            data = {}
            with open(lp, 'rb') as f:
                try:
                    f.seek(max(0, st.st_size - 524288))
                except Exception:
                    pass
                raw = f.read().decode('utf-8', 'replace')
            cur_k = ''
            for ln in raw.splitlines():
                m0 = re.search(r'worker start (\S+)', ln)
                if m0:
                    cur_k = m0.group(1)
                    continue
                m1 = re.search(r'pass1 lang=(\S+) p=([0-9.]+)', ln)
                if m1 and cur_k:
                    try:
                        data[cur_k] = (m1.group(1), float(m1.group(2)))
                    except Exception:
                        pass
            _ASR_LOG_P_CACHE['map'] = data
            _ASR_LOG_P_CACHE['mtime'] = st.st_mtime
        return _ASR_LOG_P_CACHE['map'].get(str(key))
    except Exception:
        return None


def _prob_from_dict(d):
    if not isinstance(d, dict):
        return None
    for k in ('p', 'lang_prob', 'language_probability', 'lang_confidence', 'confidence', 'lang_prob_p'):
        if d.get(k) is not None:
            try:
                v = float(d.get(k))
                if 0.0 <= v <= 1.0:
                    return v
            except Exception:
                pass
    return None


def _asr_meta_and_rows(asr_lines, asr_lang='', item=None, probe=None):
    """从多种 ASR 入参形态提取 (lang, p_or_None, rows[(t,text)])。"""
    lang = ''
    p_val = None
    raw_rows = asr_lines
    if isinstance(asr_lang, dict):
        lang = str(asr_lang.get('lang') or asr_lang.get('asr_lang') or '')
        p_val = _prob_from_dict(asr_lang)
    else:
        lang = str(asr_lang or '').strip().lower()
    if isinstance(raw_rows, dict):
        p2 = _prob_from_dict(raw_rows)
        if p2 is not None and p_val is None:
            p_val = p2
        lang = str(raw_rows.get('lang') or raw_rows.get('asr_lang') or lang or '').lower()
        raw_rows = raw_rows.get('lines') or []
    if isinstance(probe, dict):
        p3 = _prob_from_dict(probe)
        if p3 is not None and p_val is None:
            p_val = p3
        if not lang:
            lang = str(probe.get('lang') or probe.get('asr_lang') or '').lower()
    if isinstance(item, dict):
        for k in ('asr_lang_p', 'lang_prob', 'lang_confidence'):
            if item.get(k) is not None and p_val is None:
                try:
                    p_val = float(item.get(k))
                except Exception:
                    pass
        if not lang and item.get('asr_lang'):
            lang = str(item.get('asr_lang') or '').lower()
        key = str(item.get('key') or item.get('bvid') or '')
    else:
        key = ''
    rows = []
    for x in (raw_rows or []):
        if isinstance(x, dict):
            t, tx = x.get('t', x.get('start', 0.0)), x.get('text') or x.get('line') or ''
        elif isinstance(x, (list, tuple)) and len(x) >= 2:
            t, tx = x[0], x[1]
        else:
            continue
        try:
            tf = float(t)
        except Exception:
            tf = 0.0
        if str(tx or '').strip():
            rows.append((tf, str(tx)))
    if p_val is None and key:
        hit = _asr_log_lang_prob(key)
        if hit:
            if not lang:
                lang = str(hit[0] or '').lower()
            p_val = hit[1]
    return lang, p_val, rows


def _cached_asr_lang(item):
    """只读磁盘已有 ASR/语种探测缓存的 lang 字段（绝不触发新识别）。"""
    if not isinstance(item, dict):
        return ''
    key = str(item.get('key') or item.get('bvid') or '')
    if not key:
        return ''
    for suf in ('.asr.json', '.linewise_asr.json', '.local_asr.json', '.langprobe.json'):
        try:
            p = os.path.join(LYRIC_DIR, _safe_key(key) + suf)
            if os.path.isfile(p):
                with open(p, 'r', encoding='utf-8') as f:
                    d = json.load(f) or {}
                lg = str(d.get('lang') or d.get('asr_lang') or '').strip().lower()
                if lg and lg != 'auto':
                    return lg
        except Exception:
            pass
    return ''


def _asr_vocal_stats(rows):
    kept = []
    for t, tx in rows:
        s = str(tx or '').strip()
        try:
            if _is_stock_asr_line(s) or _MUSIC_ONLY_RE.match(s):
                continue
        except Exception:
            pass
        nrm = re.sub(r'[\W_]+', '', _strip_accents(s).lower())
        if len(nrm) >= 2:
            kept.append((t, nrm))
    if not kept:
        return {'n': 0, 'distinct': 0, 'span': 0.0, 'late_n': 0, 't_min': 0.0, 't_max': 0.0}
    ts = [x[0] for x in kept]
    return {
        'n': len(kept), 'distinct': len(set(x[1] for x in kept)),
        'span': max(ts) - min(ts), 'late_n': sum(1 for t in ts if t >= 35.0),
        't_min': min(ts), 't_max': max(ts),
    }


def _is_instrumental_guard(item):
    if not isinstance(item, dict):
        return False
    if item.get('instrumental') or item.get('is_instrumental'):
        return True
    try:
        return bool(_is_instrumental_like(item)) and not bool(_is_karaoke_bgm(item))
    except Exception:
        return False


def _script_hard_veto_allowed(item, rows, lang, p_val, direction):
    """只有高置信、非器乐前奏的真实异语种人声才允许一票否决候选脚本。direction='a_en' 或 'a_zh'。"""
    hint = _title_lang_hint(item) if item is not None else 'other'
    st = _asr_vocal_stats(rows)
    if _is_instrumental_guard(item):
        return False, '纯音乐/器乐条目不做语种一票否决'
    if direction == 'a_en':
        if lang in _LATIN_NON_EN_ASR_LANGS:
            return False, 'ASR 语种为非英语拉丁系(%s)，不按英文人声否决中文原词' % lang
        if hint == 'zh':
            return False, '中文歌名保护：中文候选歌词不因英文/拉丁 ASR 误判被一票否决'
        if p_val is not None and p_val < 0.70:
            return False, '英文判定置信度低(p=%.2f<0.70)，不否决中文候选' % p_val
        if st['distinct'] < 4 or (st['span'] < 18.0 and st['late_n'] == 0):
            return False, '拉丁片段仅限前奏/数量稀疏，非持续英文人声证据'
        if p_val is None and (st['distinct'] < 6 or st['late_n'] < 3 or st['span'] < 25.0):
            return False, '缺少高置信语种概率且英文唱词跨段证据不足，保守不否决中文候选'
        return True, ''
    # direction == 'a_zh'
    if hint == 'en':
        return False, '标题明确为英文版/英文歌曲，优先英文歌词而不被中文 ASR 误听否决'
    if p_val is not None and p_val < 0.65:
        return False, '中文判定置信度低(p=%.2f<0.65)，不硬否决英文候选' % p_val
    if st['distinct'] < 4 or st['span'] < 12.0:
        return False, '中文 ASR 有效唱句过少/跨度过短，不足以一票否决'
    return True, ''


def asr_script_conflict(lines, asr_lines, asr_lang='', item=None, probe=None):
    """检测候选歌词与 ASR 文本的明显语种/字符集冲突（带置信度/器乐前奏/中文歌名保护）。"""
    if isinstance(lines, dict):
        lines = lines.get('lines') or []
    lang, p_val, a_rows = _asr_meta_and_rows(asr_lines, asr_lang, item=item, probe=probe)
    c_txt = ' '.join(str(x[1] if isinstance(x, (list, tuple)) and len(x) >= 2 else (x.get('text') if isinstance(x, dict) else '')) for x in (lines or []))
    a_txt = ' '.join(tx for _t, tx in a_rows)
    if len(c_txt.strip()) < 4 or len(a_txt.strip()) < 4:
        return False, ''
    ck, ch, cl, cc = _script_counts_text(c_txt)
    ak, ah, al, ac = _script_counts_text(a_txt)
    if cc >= 10 and cc >= max(ck + ch + cl, 1) * 0.35:
        return False, ''
    if lang in _LATIN_NON_EN_ASR_LANGS:
        return False, ''
    a_zh = (ah >= 15 and ak <= 2 and al < ah * 0.6 and ac < 4)
    c_en = (cl >= 18 and ch <= 2 and ck <= 1 and cl >= max(ch + ck + cl, 1) * 0.80)
    if a_zh and c_en:
        allow, _why_n = _script_hard_veto_allowed(item, a_rows, lang, p_val, 'a_zh')
        if allow:
            return True, '音频为中文人声，候选歌词却以英文/拉丁文本为主'
        return False, ''
    a_en = (al >= 20 and ah <= 4 and ak <= 2 and ac < 4)
    c_zh = (ch >= 12 and cl <= 2 and ck <= 1 and ch >= max(ch + ck + cl, 1) * 0.80)
    if a_en and c_zh:
        allow, _why_n = _script_hard_veto_allowed(item, a_rows, lang, p_val, 'a_en')
        if allow:
            return True, '音频识别为英文/拉丁人声，候选歌词却以中文文本为主'
        return False, ''
    return False, ''


_tls_dummy = None
_PROBE_MANUAL_TLS = __import__('threading').local()

_LATIN_TITLE_NAME_STOP = frozenset((
    'the', 'and', 'for', 'with', 'from', 'this', 'that', 'live', 'ver', 'version', 'cover', 'remix',
    'feat', 'ft', 'official', 'music', 'video', 'song', 'full', 'short', 'mix', 'mashup', 'medley',
    'dj', 'ai', 'mv', 'pv', 'tv', 'op', 'ed', 'ost', 'bgm', 'hi', 'res', 'part', 'vol', 'top',
    'new', 'best', 'pro', 'plus', 'demo', 'edit', 'audio', 'lyric', 'lyrics', 'karaoke', 'inst',
))


def _title_latin_name_hit(item, name):
    """W91：标题是否以独立拉丁词原样点名了候选歌名（例：「【纯手搓】⚡ !把AIZO放大点声! ⚡」→ AIZO）。

    通用规则：中文句子只是外壳、被点名的拉丁词才是真歌名。只认「整词」命中且非泛用版本/格式词；
    日文「AのB」结构（A 是修饰/艺人名）不算点名。返回命中的归一化词（小写），否则 ''。
    """
    try:
        nn = re.sub(r'[^a-z0-9]+', '', _norm(name or ''))
    except Exception:
        return ''
    if len(nn) < 3 or not re.fullmatch(r'[a-z0-9]+', nn) or nn in _LATIN_TITLE_NAME_STOP:
        return ''
    it = item if isinstance(item, dict) else {}
    raw_title = ' '.join(str(it.get(k) or '') for k in ('main_title', 'title', 'part'))
    nt = _norm(raw_title)
    for m in re.finditer(r'(?<![a-z0-9])' + re.escape(nn) + r'(?![a-z0-9])', nt):
        if nt[m.end():m.end() + 1] == 'の':
            continue
        return nn
    # W95：标题党标题不含歌名时，视频标签原样点名拉丁歌名（如 tag「oblivious」）同样视为点名；
    # 只认整条标签归一化后与候选歌名完全相等，避免标签描述词误伤。
    try:
        if it.get('bvid'):
            for tg in (_video_tags(it) or []):
                if _norm(tg) == nn:
                    return nn
    except Exception:
        pass
    return ''


def _candidate_script_version_block(item, lines, song_name=''):
    """自动候选的语种版本守卫：英文版拒中文填词版；中文歌名（未标日文版）拒日文假名主导词。"""
    if getattr(_PROBE_MANUAL_TLS, 'manual', False):
        return ''
    if not lines:
        return ''
    hint = _title_lang_hint(item)
    nm = str(song_name or '')
    if hint == 'en':
        if _is_zh_dominant_lines(lines):
            return '视频标注英文版/英文歌，候选为中文填词/中文歌词'
        if re.search(r'中文版|国语版|中文填词|国语填词', nm) and not re.search(r'英文|english', nm, re.I):
            return '视频为英文版本，候选名称标注中文版'
    if hint == 'zh' and _is_kana_dominant_lines(lines):
        # W91：中文句子外壳里整词点名了拉丁歌名（如「把AIZO放大点声」），不按「中文曲名」拦日文原词
        # 调用方可能传纯歌名（song_name）或「歌名 - 歌手」组合（match），两者都认
        _named_lat = _title_latin_name_hit(item, nm)
        if not _named_lat:
            for _nm_seg in re.split(r'\s+[-–—]\s+', nm or ''):
                if _title_latin_name_hit(item, _nm_seg):
                    _named_lat = _nm_seg
                    break
        if _named_lat:
            return ''
        return '视频为中文曲名且未标日文版，候选为日文假名主导歌词（防精卫类误配日文）'
    return ''


# ----------------------------------------------------------------------------
# W16-L 统一容错：ASR 外语误听写（俄语→波兰语/拉丁、日语→韩语等）与错歌守卫
# ----------------------------------------------------------------------------
_HANGUL_RE = re.compile(r'[\uac00-\ud7af\u1100-\u11ff]')
_KANA_RE = re.compile(r'[\u3040-\u30ff]')
_LATIN_RE = re.compile(r'[A-Za-z\u00c0-\u024f]')


def _script_kind_of_text(txt):
    """粗判文本主书写系统：cyr/ja/ko/zh/latin/''（用于识别 ASR 语种误判，不做精确语种分类）。"""
    s = str(txt or '')
    kana = len(_KANA_RE.findall(s))
    han = len(re.findall(r'[\u4e00-\u9fff]', s))
    hangul = len(_HANGUL_RE.findall(s))
    cyr = len(_CYR_SCRIPT_RE.findall(s))
    lat = len(_LATIN_RE.findall(s))
    if kana >= 2 and kana >= (han + cyr + hangul) * 0.15:
        return 'ja'
    if hangul >= 6 and hangul >= (lat + cyr + han) * 0.35:
        return 'ko'
    if cyr >= 8 and cyr >= lat * 1.2:
        return 'cyr'
    if han >= 8 and lat < han * 0.25 and cyr < han * 0.25:
        return 'zh'
    # 拉丁为主但混入少量西里尔（如波兰语 ASR 后半段偶尔转对俄语）仍判 latin，便于识别“俄语原词 vs 拉丁误听写”
    if lat >= 10 and han < lat * 0.3 and cyr < lat * 0.9:
        return 'latin'
    return ''


def _lines_text_blob(lines):
    out = []
    for x in (lines or []):
        if isinstance(x, dict):
            t = x.get('text') or x.get('line') or ''
        elif isinstance(x, (list, tuple)) and len(x) >= 2:
            t = x[1]
        else:
            t = ''
        if t:
            out.append(str(t))
    return ' '.join(out)


def asr_lang_mismatch(cand_lines, asr_lines, item=None):
    """候选原词与 ASR 文本的书写系统错位判定（W16-L 统一容错）。

    Whisper 在唱歌场景常把外语按近似发音转写到另一书写系统：俄语被写成波兰语/英语拉丁字母
    （BV1Ec4117735/为俄罗斯服役 bcut）、日语被写成韩语谚文（BV1712Z.../《攻击战》ASR lang=ko）。
    此时按字符重合度否决候选原词会误杀正确原词并回落到空耳 ASR。命中错位时返回 (True, reason)，
    上层应：① 不拿内容重合度否决/排序候选；② 按标题歌名相关度 + 时长覆盖选源；
    ③ 用 ASR 有效人声跨度对原词做线性拟合打轴（fit_lines_to_vocal_span），并标注为线性拟合。
    返回 (unreliable, reason)；书写系统一致时返回 (False, '')。
    """
    c_txt = _lines_text_blob(cand_lines)
    a_txt = _lines_text_blob(asr_lines)
    if len(c_txt.strip()) < 6 or len(a_txt.strip()) < 6:
        return False, ''
    cs = _script_kind_of_text(c_txt)
    as_ = _script_kind_of_text(a_txt)
    if not cs or not as_ or cs == as_:
        return False, ''
    # 俄语原词(西里尔) 被听成 拉丁转写(波兰/英语/拼音音译)
    if cs == 'cyr' and as_ == 'latin':
        return True, 'ASR 把西里尔语原词按发音误转写为拉丁文本（俄语→波兰/英语音译）'
    # 日语原词(假名/汉字) 被听成 韩语谚文（或反过来日语歌标题配谚文 ASR）
    if cs == 'ja' and as_ == 'ko':
        return True, 'ASR 把日语原词误判为韩语并输出谚文音译'
    if cs == 'ko' and as_ == 'latin':
        return True, 'ASR 把韩语原词按发音误转写为拉丁文本'
    if cs == 'zh' and as_ in ('ko', 'latin'):
        return True, 'ASR 把中文原词误判为其他语种（谚文/拉丁音译）'
    if cs == 'cyr' and as_ == 'ja':
        return True, 'ASR 把俄语原词误判为日语'
    return False, ''


def asr_vocal_span(asr_lines, dur=0.0):
    """从 ASR 行推算有效人声时间跨度 (first, last, n)：跳过制作名单/多语字幕组署名/纯音乐占位/Whisper 幻觉循环行。"""
    _junk_credit_re = re.compile(
        r'字幕|翻譯|翻译|校对|時間軸|时间轴|压制|壓制|片源|錄製|录制|拍攝|拍摄|剪輯|剪辑|subtitle|subtitl|transcri|translat|'
        r'captions?\b|продолжение|субтитр|конец|montaż|zastrzeżone|opracowanie|realizacja|®|©|all rights reserved', re.I)
    raw_rows = []
    for x in (asr_lines or []):
        if isinstance(x, dict):
            t, txt, e = x.get('t', x.get('start')), x.get('text'), x.get('end')
        elif isinstance(x, (list, tuple)) and len(x) >= 2:
            t, txt = x[0], x[1]
            e = x[2] if len(x) >= 3 else None
        else:
            continue
        try:
            tt = float(t)
        except Exception:
            continue
        s = str(txt or '').strip()
        if not s:
            continue
        try:
            if _is_stock_asr_line(s) or _is_credit_line(s):
                continue
        except Exception:
            pass
        if _junk_credit_re.search(s):
            continue
        if re.fullmatch(r'(?i)♪+|[\W_]+|(?:oh|ah|la|na|da|wo|o|ha|en|nu|the)+', re.sub(r'\s+', '', s)):
            continue
        if len(re.sub(r'[\s\W_]+', '', s)) < 2:
            continue
        try:
            ee = float(e) if e is not None else tt + 2.0
        except Exception:
            ee = tt + 2.0
        if ee <= tt:
            ee = tt + 1.0
        raw_rows.append((max(0.0, tt), ee, re.sub(r'[\s\W_]+', '', s).lower()))
    if not raw_rows:
        return None, None, 0
    # 过滤 Whisper 退化循环幻觉（同一句反复出现 >=4 次且占比高，如 "w tym roku" 连续 40 行）
    from collections import Counter as _C
    cnt = _C(r[2] for r in raw_rows)
    n_all = len(raw_rows)
    loop_txt = {k for k, v in cnt.items() if v >= 4 and (v >= max(4, n_all * 0.2))}
    rows = [(r[0], r[1]) for r in raw_rows if r[2] not in loop_txt]
    if len(rows) < max(1, n_all // 3):
        rows = [(r[0], r[1]) for r in raw_rows]
    if not rows:
        return None, None, 0
    first = min(r[0] for r in rows)
    last = max(r[1] for r in rows)
    if dur and dur > 0:
        first = min(first, float(dur))
        last = min(last, float(dur))
    return round(first, 2), round(last, 2), len(rows)


def fit_lines_to_vocal_span(lines, asr_lines, dur=0.0):
    """把候选原词时间轴按 ASR 有效人声跨度线性拟合（只改时间、不改文字，W16-L）。

    用于 ASR 语种误听写无法逐字锚定时：把原词首句对齐到人声起点、末句对齐到人声末点。
    返回 (new_lines, scale, shift, info)；无有效人声跨度或行数<2 时返回 (原 lines, 1.0, 0.0, {...})。
    """
    clean = []
    for x in (lines or []):
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            try:
                clean.append([float(x[0]), str(x[1] or '').strip()])
            except Exception:
                continue
        elif isinstance(x, dict) and x.get('text'):
            try:
                clean.append([float(x.get('t') or x.get('start') or 0), str(x.get('text') or '').strip()])
            except Exception:
                continue
    clean = [x for x in clean if x[1]]
    first_v, last_v, n_v = asr_vocal_span(asr_lines, dur)
    info = {'vocal_first': first_v, 'vocal_last': last_v, 'vocal_lines': n_v}
    if len(clean) < 2 or first_v is None or last_v is None or last_v - first_v < 3.0:
        return clean, 1.0, 0.0, info
    try:
        clean.sort(key=lambda r: r[0])
        src_first, src_last = clean[0][0], clean[-1][0]
        if src_last - src_first < 1.0:
            return clean, 1.0, 0.0, info
        scale = (last_v - first_v) / (src_last - src_first)
        if scale < 0.5 or scale > 2.0:
            return clean, 1.0, 0.0, info
        shift = first_v - src_first * scale
        out = []
        for t, txt in clean:
            nt = t * scale + shift
            if nt < 0:
                nt = 0.0
            if dur and dur > 0 and nt > float(dur):
                nt = max(0.0, float(dur) - 0.2)
            out.append([round(nt, 2), txt])
        out.sort(key=lambda r: r[0])
        info.update({'scale': round(scale, 4), 'shift': round(shift, 3), 'applied': True})
        return out, round(scale, 4), round(shift, 3), info
    except Exception:
        return clean, 1.0, 0.0, info


# ---------------------------------------------------------------------------
# 翻唱/裁剪/剪辑版：从原曲歌词中抽取本曲实际唱到的对应句（W17-L）
# ---------------------------------------------------------------------------
_SUB_JUNK_RE = re.compile(
    r'字幕|翻譯|翻译|校对|時間軸|时间轴|压制|壓制|片源|錄製|录制|拍攝|拍摄|剪輯|剪辑|subtitle|subtitl|transcri|translat|'
    r'captions?\b|продолжение|субтитр|конец|montaż|zastrzeżone|opracowanie|realizacja|®|©|all rights reserved', re.I)


def _sub_clean_asr(asr_lines):
    """抽取用：把 ASR 行清洗为 [[t, end, text]]（去空行/署名/纯语气/循环幻听），保留原始时间。"""
    out = []
    for x in (asr_lines or []):
        if isinstance(x, dict):
            t, txt, e = x.get('t', x.get('start')), x.get('text'), x.get('end')
        elif isinstance(x, (list, tuple)) and len(x) >= 2:
            t, txt = x[0], x[1]
            e = x[2] if len(x) >= 3 else None
        else:
            continue
        try:
            tt = float(t)
        except Exception:
            continue
        s = str(txt or '').strip()
        if not s or len(_lw_norm(s)) < 2:
            continue
        try:
            if _is_stock_asr_line(s) or _is_credit_line(s):
                continue
        except Exception:
            pass
        if _SUB_JUNK_RE.search(s):
            continue
        if re.fullmatch(r'(?i)(?:oh|ah|la|na|da|wo|o|ha|en|nu|yeah|hey|mm+|hm+)+', re.sub(r'\s+', '', s)):
            continue
        try:
            ee = float(e) if e is not None else tt + max(1.2, len(_lw_norm(s)) * 0.32)
        except Exception:
            ee = tt + 1.5
        if ee <= tt:
            ee = tt + 1.2
        out.append([max(0.0, tt), ee, s])
    return out


def _sub_char_locate(ln, s_chars, bg_idx, chars):
    """在逐字人声 chars 中全局定位歌词行 ln 的最佳匹配，返回 (score, onset_time)。"""
    n = len(ln)
    m = len(s_chars)
    if n < 3 or m < n:
        return 0.0, None
    votes = {}
    k_cnt = min(8, max(3, n - 1))
    ks = sorted(set(int(round(k * (n - 2) / max(1, k_cnt - 1))) for k in range(k_cnt)))
    for k in ks:
        if k < 0 or k + 1 >= n:
            continue
        for p in bg_idx.get(ln[k:k + 2], ()):
            imp = p - k
            if 0 <= imp < m:
                bkt = int(round(imp / 4.0))
                votes[bkt] = votes.get(bkt, 0.0) + 1.0
    if not votes:
        return 0.0, None
    best_sc, best_t = 0.0, None
    for bkt, _v in sorted(votes.items(), key=lambda kv: -kv[1])[:8]:
        sc, op, _pe = _lw_pair_sim(ln, s_chars, max(0, bkt * 4))
        if sc > best_sc and op < m:
            best_sc, best_t = sc, float(chars[op][1])
    return best_sc, best_t


def extract_sung_subset(cand_lines, asr_lines, dur=0.0, chars=None, item=None,
                        min_explained=0.82, min_unmatched_frac=0.10):
    """翻唱/裁剪/剪辑版统一方案：按本曲真实人声从原曲歌词中抽取实际唱到的对应句并给实测时间。

    与原逻辑（整首原词按线性拟合/锚点插值硬塞进时间轴，中间穿插未唱句）相反：
    本函数只保留本曲真正唱到的原句（文字仍用原词干净文本，时间取本曲 ASR 实测起点），
    未唱到的原句直接剔除。翻唱删段、剪辑删段、仅剪短首尾（锚点重映射）通用。

    宁可保守（证据不足返回 None 交回原流程，保留整首），启用需同时满足：
      1) 候选原词 >= 6 句且本曲 ASR 有效行 >= 5；
      2) 本曲 ASR 人声时间跨度覆盖全曲（首句 <= 35% dur、末句 >= 72% dur）→ 排除只识别了前段的 ASR；
      3) ASR 行高比例能对应回候选原词（explained_ratio >= 0.82，未对应行 <= 15%）→ ASR 可信且确实在唱这首歌；
      4) 候选原词中有显著比例句子在全曲人声/逐字 chars 里均无对应（>= max(2, 15%) 句）→ 这些句确实没唱；
      5) 抽取后剩 >= max(4, 20% 原词) 句。
    返回 (subset_lines, info)；不适用返回 (None, info)。
    """
    info = {'applied': False, 'total': 0, 'kept': 0, 'removed': 0, 'explained_ratio': 0.0,
            'asr_lines': 0, 'matched_asr': 0, 'chars_rescued': 0, 'reason': ''}
    try:
        dur = float(dur or 0)
    except Exception:
        dur = 0.0
    if dur > 600.0:
        info['reason'] = '长视频/合集（>600s）不按单曲原词抽句铺全片'
        return None, info
    title_it = str((item or {}).get('title') or '')
    rom_blob = ' '.join(str(x[1] or '') for x in (cand_lines or [])[:40] if isinstance(x, (list, tuple)) and len(x) >= 2)
    if _looks_romance_lang_text(rom_blob) and not re.search(r'剪辑|片段|删减|短版|\bcut\b', title_it, re.I):
        info['reason'] = '西语/葡语原词默认整首保留，避免锚点稀疏误抽删句'
        return None, info
    cand = []
    for x in (cand_lines or []):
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
            if _is_credit_line(txt):
                continue
        except Exception:
            pass
        ln = _lw_norm(txt)
        if len(ln) < 2:
            continue
        cand.append({'i': len(cand), 't': t, 'txt': txt, 'ln': ln})
    info['total'] = len(cand)
    if len(cand) < 6:
        info['reason'] = '候选原词不足 6 句'
        return None, info
    rows = _sub_clean_asr(asr_lines)
    if dur > 0:
        rows = [r for r in rows if r[0] <= dur + 1.5]
    info['asr_lines'] = len(rows)
    if len(rows) < 5:
        info['reason'] = '本曲 ASR 有效行不足 5 句'
        return None, info
    # 2) ASR 人声必须覆盖整曲（只识别前段/中途截断的 ASR 不足以判定哪些句没唱）
    if dur > 60.0:
        first_a = min(r[0] for r in rows)
        last_a = max(r[1] for r in rows)
        if first_a > dur * 0.35 or last_a < dur * 0.72:
            info['reason'] = 'ASR 仅覆盖 %.0f~%.0fs/%.0fs，不足以判定未唱句' % (first_a, last_a, dur)
            return None, info
    # 3) ASR 行 → 候选原词最佳匹配
    matched = []
    asr_best = []
    for ai, r in enumerate(rows):
        best_i, best_s, second = -1, 0.0, 0.0
        for c in cand:
            s = _text_sim(r[2], c['txt'])
            if s > best_s:
                second = best_s
                best_s, best_i = s, c['i']
            elif s > second:
                second = s
        asr_best.append((ai, best_i, best_s, second))
        if best_s >= 0.56 and best_i >= 0:
            matched.append((ai, best_i, best_s, float(r[0])))
    explained_ratio = len(matched) / float(max(1, len(rows)))
    info['explained_ratio'] = round(explained_ratio, 3)
    info['matched_asr'] = len(matched)
    unexplained = len(rows) - len(matched)
    if explained_ratio < float(min_explained) or unexplained > max(2, int(len(rows) * 0.15)):
        info['reason'] = 'ASR 行与原词对应率 %.2f 不足（可能听写错词/错歌）' % explained_ratio
        return None, info
    if len(matched) < 5:
        info['reason'] = '命中 ASR 行不足 5 句'
        return None, info
    matched_c = set(ci for _ai, ci, _s, _t in matched)
    # 逐字人声复核：ASR 文本听错/漏句但本曲确实唱了的原句，用逐字 chars 救回，避免误删真唱句
    chars = chars or []
    s_chars, bg_idx = None, None
    if len(chars) >= 60:
        s_chars = [c[0] for c in chars]
        bg_idx = {}
        for j in range(len(s_chars) - 1):
            bg = s_chars[j] + s_chars[j + 1]
            if bg not in bg_idx:
                bg_idx[bg] = [j]
            elif len(bg_idx[bg]) < 160:
                bg_idx[bg].append(j)
    rescued = []
    if s_chars is not None:
        for c in cand:
            if c['i'] in matched_c or len(c['ln']) < 4:
                continue
            sc, t_hit = _sub_char_locate(c['ln'], s_chars, bg_idx, chars)
            if sc >= 0.62 and t_hit is not None and (dur <= 0 or t_hit <= dur + 1.0):
                rescued.append((c['i'], t_hit))
                matched_c.add(c['i'])
    info['chars_rescued'] = len(rescued)
    # 未命中文本但本曲在同一时段确实另有一句「未被任何命中句认领」的人声（ASR 听错/漏句）→ 按该人声时间保留，避免丢句；
    # 若估算时段已被人声命中句占满（翻唱连着唱跳过原词某段时后续句整体前移覆盖）或根本无人声（剪辑剪掉）→ 认定没唱。
    kept_uncertain = []
    if len(matched) >= 4:
        pts = [(float(cand[ci]['t']), float(t_asr)) for _ai, ci, _s, t_asr in matched]
        a_fit, b_fit = 1.0, 0.0
        try:
            n_pt = len(pts)
            sx = sum(p[0] for p in pts)
            sy = sum(p[1] for p in pts)
            sxx = sum(p[0] * p[0] for p in pts)
            sxy = sum(p[0] * p[1] for p in pts)
            den = n_pt * sxx - sx * sx
            if abs(den) > 1e-6:
                a_fit = (n_pt * sxy - sx * sy) / den
                b_fit = (sy - a_fit * sx) / n_pt
            if a_fit < 0.35 or a_fit > 2.5:
                sp = max(1.0, pts[-1][0] - pts[0][0])
                a_fit = (pts[-1][1] - pts[0][1]) / sp
                b_fit = pts[0][1] - a_fit * pts[0][0]
        except Exception:
            a_fit, b_fit = 1.0, 0.0
        claimed_asr = set(ai for ai, _ci, _s, _t in matched)
        asr_times = [(ri, float(r[0])) for ri, r in enumerate(rows)]
        for c in cand:
            if c['i'] in matched_c or len(c['ln']) < 4:
                continue
            t_est = a_fit * float(c['t']) + b_fit
            if t_est < 0 or (dur > 0 and t_est > dur):
                continue
            d_est = max(2.2, min(7.0, len(c['ln']) * 0.42))
            cand_rows = [(abs(rt - t_est), ri, rt) for ri, rt in asr_times
                         if ri not in claimed_asr and (t_est - 2.2) <= rt <= (t_est + d_est + 1.2)]
            if not cand_rows:
                continue
            _d, ri_best, t_row = min(cand_rows)
            kept_uncertain.append((c['i'], max(0.0, t_row)))
            claimed_asr.add(ri_best)
            matched_c.add(c['i'])
    info['kept_uncertain'] = len(kept_uncertain)
    unmatched = [c for c in cand if c['i'] not in matched_c]
    info['removed'] = len(unmatched)
    need_drop = max(2, int(len(cand) * float(min_unmatched_frac) + 0.999))
    if len(unmatched) < need_drop:
        info['reason'] = '未唱句仅 %d/%d，未达抽取门槛（按整首原词处理）' % (len(unmatched), len(cand))
        return None, info
    if len(matched_c) < max(4, int(len(cand) * 0.20)):
        info['reason'] = '抽取后仅剩 %d/%d 句，过少不启用' % (len(matched_c), len(cand))
        return None, info
    # 4) 组装：每个命中的 ASR 行人声起点 + 对应原词干净文本；逐字救回的句子用其真实起音时间
    txt_of = {c['i']: c['txt'] for c in cand}
    raw = []
    for _ai, ci, _s, t_asr in matched:
        raw.append([round(float(t_asr), 2), txt_of.get(ci) or ''])
    for ci, t_hit in rescued:
        raw.append([round(float(t_hit), 2), txt_of.get(ci) or ''])
    for ci, t_est in kept_uncertain:
        raw.append([round(float(t_est), 2), txt_of.get(ci) or ''])
    raw = [x for x in raw if x[1]]
    raw.sort(key=lambda r: (r[0], r[1]))
    out = []
    prev_t = -10.0
    for t, txt in raw:
        if dur > 0 and t > dur - 0.15:
            t = max(0.0, dur - 0.2)
        if out and t <= prev_t:
            t = round(prev_t + 0.2, 2)
        if out and _lw_norm(out[-1][1]) == _lw_norm(txt) and (t - prev_t) < 1.2:
            continue
        out.append([round(max(0.0, t), 2), txt])
        prev_t = t
    if len(out) < 4:
        info['reason'] = '抽取结果不足 4 句'
        return None, info
    info.update({'applied': True, 'kept': len(out), 'removed': max(0, len(cand) - len(matched_c)),
                 'reason': ''})
    return out, info


def pick_entry_by_asr_content(entries, min_gap=0.20, min_best=0.45):
    """候选横向择优：entries 为含 rank/content 的 dict 列表；内容重合显著更高的同名候选优先。"""
    seq = list(entries or [])
    if not seq:
        return -1
    best_i, best_r = 0, -1e18
    for i, it in enumerate(seq):
        try:
            r = float(it.get('rank') or 0)
        except Exception:
            r = 0.0
        if r > best_r:
            best_r, best_i = r, i
    max_c = 0.0
    for it in seq:
        try:
            max_c = max(max_c, float(it.get('content') or 0))
        except Exception:
            pass
    if max_c < min_best:
        return best_i
    try:
        bc = float(seq[best_i].get('content') or 0)
    except Exception:
        bc = 0.0
    if bc >= max_c - 0.06 or (max_c - bc) < min_gap:
        return best_i
    pick, pick_r = -1, -1e18
    for i, it in enumerate(seq):
        try:
            c = float(it.get('content') or 0)
            r = float(it.get('rank') or 0)
        except Exception:
            continue
        if c >= max_c - 0.06 and r > pick_r:
            pick, pick_r = i, r
    return pick if pick >= 0 else best_i


def _pick_best_timed_candidate(cands, item, queries, source, source_name, fetch_lines, min_score=25, top_n=5, align=True, want_alts=False):
    """从多个候选曲里实际取出时间轴歌词，综合元数据分、时长覆盖、音频对轴与本机识别文本核对选最优。"""
    if not cands:
        return None
    dur = _it_dur(item)
    asr_lines = _asr_text_lines(item)
    has_asr = len(asr_lines) >= 2
    max_n = max(top_n, 16) if has_asr else top_n
    best = None
    _evals = []
    evaluated = 0
    fetched = 0
    fetch_budget = max(18, max_n * 4)

    def _gen_cand_lines():
        # W111：按窗口并发预取候选歌词，按原候选顺序逐条产出；外层评估顺序/名额/终止条件与串行完全一致
        _lst = [(sc, song, q) for (sc, song, q) in cands if not (sc < min_score and not has_asr)]
        _win = max(4, min(12, int(max_n or 5) + 2))
        from concurrent.futures import ThreadPoolExecutor as _TPE_cl
        def _one(s_):
            try:
                return (fetch_lines(s_), None)
            except Exception as e_:
                return (None, e_)
        with _TPE_cl(max_workers=6, thread_name_prefix='lrc-fetch') as _ex_cl:
            for _cs in range(0, len(_lst), _win):
                _chunk = _lst[_cs:_cs + _win]
                _futs = [_ex_cl.submit(_one, _c[1]) for _c in _chunk]
                for (_sc, _sg, _q), _fu in zip(_chunk, _futs):
                    _ls, _er = _fu.result()
                    yield (_sc, _sg, _q, _ls, _er)

    for sc, song, q, lines, ferr in _gen_cand_lines():
        if evaluated >= max_n or fetched >= fetch_budget:
            break
        fetched += 1
        if ferr is not None:
            app.log('lyric candidate fetch failed:', source, repr(ferr)[:80])
            lines = None
        if not lines or len(lines) < 4:
            continue
        lines = _ne_real_lines(lines) if source == 'netease' else lines
        # W95：过滤网易云 LRC 内嵌的「歌手-歌名 / 歌名-歌手」元信息行（如「Kalafina-oblivious」），只删与候选歌手/歌名整行相等者
        if source == 'netease' and isinstance(song, dict):
            try:
                _nm_n = _norm(song.get('name') or '')
                _ar_ns = [_norm(a.get('name') if isinstance(a, dict) else a) for a in (song.get('artists') or [])]
                if _nm_n and _ar_ns:
                    _meta_forms = set()
                    for _an in _ar_ns:
                        if _an:
                            _meta_forms.add(_an + _nm_n)
                            _meta_forms.add(_nm_n + _an)
                    _kept = [x for x in lines if _norm(x[1] if isinstance(x, (list, tuple)) and len(x) >= 2 else '') not in _meta_forms]
                    if len(_kept) >= 4:
                        lines = _kept
            except Exception:
                pass
        if len(lines) < 4:
            continue
        _sg_nm0 = str(song.get('name') or song.get('trackName') or song.get('filename') or '') if isinstance(song, dict) else ''
        _vb_why0 = _candidate_script_version_block(item, lines, _sg_nm0)
        if _vb_why0:
            continue
        # 语种/字符集明显冲突的候选直接淘汰（带 p 置信度与器乐前奏守卫，防中文歌前奏被误判英文后误拒中文原词）
        if has_asr:
            try:
                _cf, _cf_reason = asr_script_conflict(lines, asr_lines, _cached_asr_lang(item) or str(item.get('asr_lang') or ''), item=item)
            except Exception:
                _cf = False
            if _cf:
                app.log('lyric candidate script conflict:', source, _cf_reason, repr(song.get('name') if isinstance(song, dict) else '')[:60])
                continue
        # W16-L：ASR 语种误听写（俄语→波兰/拉丁、日语→韩语等）时，内容重合度不适用，
        # 不据此淘汰候选；改用歌名/时长/覆盖选优，随后按 ASR 人声跨度线性拟合时间轴。
        _asr_unrel, _asr_unrel_why = (False, '')
        if has_asr:
            try:
                _asr_unrel, _asr_unrel_why = asr_lang_mismatch(lines, asr_lines, item)
            except Exception:
                _asr_unrel, _asr_unrel_why = False, ''
        # 只有真实拿到有效歌词的候选才占用 top_n 评估名额（无歌词纯音乐不再挤掉有词候选）
        evaluated += 1
        auto_off = 0.0
        orig_line_count = len(lines)
        asr_ratio, asr_avg, asr_off = (_asr_match_info(lines, asr_lines) if (has_asr and not _asr_unrel) else (0.0, 0.0, None))
        # W16-L：候选取回时即按常规单曲覆盖门槛预检（与 _get_lyrics_core/_eval_one 同口径），
        # 避免短版/片段候选先胜出、随后才在汇合层被覆盖门槛整源否决。
        try:
            _min_ratio_p = regular_cover_min_ratio(item, dur)
        except Exception:
            _min_ratio_p = None
        ok_v, why = _validate_lines(lines, dur, True, min_ratio=_min_ratio_p)
        rescue_flags = {}
        rescue_note = ''
        if not ok_v:
            try:
                _rl, _rn, _rf = rescue_timeline_lines(lines, dur, min_ratio=_min_ratio_p)
                if _rl and _rf and _validate_lines(_rl, dur, True, min_ratio=_min_ratio_p)[0] and not lyric_overrun_bad(_rl, dur)[0]:
                    lines, ok_v, why, rescue_flags, rescue_note = _rl, True, '', _rf, _rn
            except Exception:
                pass
        last_t = max(float(x[0]) for x in lines)
        first_t = min(float(x[0]) for x in lines)
        # ok_v 已合格时仅轻度惩罚尾部长闲谈（直播/翻唱曲终后有 MC 闲聊很常见），不合格才做强跨度惩罚
        if dur > 30:
            span_pen = (max(0.0, (1.0 - last_t / dur) - 0.15) * 8) if ok_v else (abs(1.0 - min(1.3, last_t / dur)) * 28)
        else:
            span_pen = 0
        aligned = False
        flux_score = 0.0
        # 音频/本机识别核对对轴：时间轴本身已合格的在线 LRC 不再因「首行晚于 2 秒/覆盖率略低」去强行改轴
        need_align = (not ok_v) or has_asr
        if align and need_align:
            try:
                al_lines, al_off, al_ok, flux_score = _auto_align_with_audio(lines, item, dur)
                if al_lines is not None:
                    if has_asr:
                        if al_ok:
                            lines, auto_off, ok_v, aligned = al_lines, al_off, al_ok, True
                    elif (not ok_v) and al_ok and abs(al_off) >= 0.45:
                        lines, auto_off, ok_v = al_lines, al_off, al_ok
                        aligned = True
            except Exception as e:
                app.log('auto align candidate err:', repr(e)[:80])
        # 裁剪后覆盖越接近片段时长越好（优先完整版而不是只唱了一半的短编版/试听版）
        cov_bonus = 0.0
        if dur > 30 and lines:
            try:
                end_t = max(float(x[0]) for x in lines)
                cover = end_t / float(dur)
                if cover >= 0.80:
                    cov_bonus = min(40.0, (cover - 0.75) * 120.0)
            except Exception:
                cov_bonus = 0.0
        if has_asr and not _asr_unrel:
            rank = sc * 0.75 + (22 if ok_v else -18) + (16 if aligned else -min(12, span_pen))
            if aligned:
                rank += min(14, max(0.0, flux_score or 0))
            rank += cov_bonus
            rank += asr_ratio * 160.0 + (25.0 if asr_ratio >= 0.25 else 0.0) - (50.0 if asr_ratio < 0.08 else 0.0)
        else:
            try:
                _am_rank = _artist_match_info(song, item, ([q] if q else []) + list(queries or [])[:4])[0]
            except Exception:
                _am_rank = 0
            # 歌手匹配加成（最高约 +12）与实际歌词语言小权重决胜（±5 内），不压过歌名与时长结构分
            rank = sc * 0.75 + (22 if ok_v else -18) - span_pen + min(30.0, _am_rank) * 0.4 + _lang_bonus(item, lines) * 0.6 + cov_bonus * 0.5
            if aligned:
                rank = sc * 0.75 + (16 if ok_v else -10) + min(14, max(0.0, flux_score or 0)) + cov_bonus
        _payload = (rank, song, q, lines, sc, auto_off, ok_v, orig_line_count, asr_ratio, _asr_unrel, _asr_unrel_why,
                    dict(rescue_flags), rescue_note)
        _evals.append({'rank': rank, 'content': (asr_ratio if (has_asr and not _asr_unrel) else 0.0), 'payload': _payload})
        if best is None or rank > best[0]:
            best = _payload
    if not best:
        return None
    if has_asr and len(_evals) > 1:
        try:
            _idx = pick_entry_by_asr_content(_evals)
            if _idx >= 0:
                best = _evals[_idx]['payload']
        except Exception:
            pass
    _rk, song, q, lines, sc, auto_off, ok_v, orig_line_count, asr_ratio, _asr_unrel, _asr_unrel_why, rescue_flags, rescue_note = best
    if source == 'netease':
        _m, artists = _artist_match_info(song, item, queries)
        artist_str = ' / '.join(artists)
        match_str = (song.get('name') or '') + ((' - ' + artist_str) if artist_str else '')
    else:
        match_str = (song.get('match_name') or '') if isinstance(song, dict) else ''
    if source == 'netease':
        pure_song_name = str(song.get('name') or '')
    elif source == 'lrclib':
        pure_song_name = str(song.get('trackName') or '')
    elif source == 'kuwo':
        pure_song_name = str(song.get('name') or song.get('songname') or '')
    elif source == 'kugou':
        _fn0 = str(song.get('filename') or song.get('match_name') or '')
        _ps0 = re.split(r'\s+-\s+', _fn0, maxsplit=1)
        pure_song_name = str(_ps0[1] if len(_ps0) == 2 else _fn0).strip()
    else:
        pure_song_name = ''
    res = {
        'ok': True, 'source': source, 'source_name': source_name,
        'match': match_str, 'query': q, 'score': round(sc, 1),
        'song_name': pure_song_name,
        'aliases': ([v for v in (
            (lambda x: ([x] if isinstance(x, str) else list(x)) if x else [])(song.get('aliases') or song.get('alia') or song.get('alias'))
            + (lambda x: ([x] if isinstance(x, str) else list(x)) if x else [])(song.get('tns'))
        ) if v is not None][:8]),
        'name_ns': song.get('name_ns'),
        'has_time': True, 'lines': lines, 'time_ok': bool(ok_v),
        'auto_offset': round(auto_off, 2),
    }
    if rescue_flags:
        res.update(rescue_flags)
        if rescue_note:
            res['align_note'] = rescue_note
    if source == 'netease' and song.get('id'):
        res['song_id'] = song.get('id')
    if len(lines) < orig_line_count - 2:
        res['align_note'] = '已识别为截短片段：完整版歌词已按音频定位并裁剪片段外内容（偏移 %+0.1fs）' % auto_off
        res['seg_fitted'] = True
    elif auto_off:
        res['align_note'] = '已按音频自动对轴 %+0.1fs' % auto_off
    if has_asr and not _asr_unrel:
        res['asr_match'] = round(asr_ratio, 2)
    if _asr_unrel:
        res['asr_lang_mismatch'] = True
        res['asr_unreliable_reason'] = _asr_unrel_why
    if want_alts:
        # [recall-upstream] 零新增网络：把本次已取回并校验过的其余候选(_evals)作为同源备选附带到 _lw_alts；
        # 仅 _lw_fetch_lrc_multi 在 BM_RECALL_UPSTREAM 开启时请求并弹出，其它调用方返回结构不变。
        try:
            def _lw_alt_sig(ls, sv):
                try:
                    return ('|'.join(str(x[1]) for x in (ls or []))[:600], round(float(sv or 0.0), 1))
                except Exception:
                    return ('', 0.0)
            _seen_alt = {_lw_alt_sig(lines, sc)}
            _alts_out = []
            for _ev in sorted(_evals or [], key=lambda e: -float((e.get('payload') or (0,))[0] or 0.0)):
                if len(_alts_out) >= 3:
                    break
                _pl = _ev.get('payload')
                if not _pl or _pl is best:
                    continue
                (_rk2, _song2, _q2, _lines2, _sc2, _off2, _okv2, _orig_n2,
                 _ar2, _unrel2, _uwhy2, _rf2, _rn2) = _pl
                if not _okv2 or not _lines2 or len(_lines2) < 4:
                    continue
                _sig2 = _lw_alt_sig(_lines2, _sc2)
                if _sig2 in _seen_alt:
                    continue
                _seen_alt.add(_sig2)
                if source == 'netease':
                    try:
                        _m2, _art2 = _artist_match_info(_song2, item, queries)
                        _match2 = str(_song2.get('name') or '') + ((' - ' + ' / '.join(_art2)) if _art2 else '')
                    except Exception:
                        _match2 = str((_song2 or {}).get('name') or '') if isinstance(_song2, dict) else ''
                    _pure2 = str((_song2 or {}).get('name') or '') if isinstance(_song2, dict) else ''
                elif source == 'lrclib':
                    _match2 = str((_song2 or {}).get('match_name') or (_song2 or {}).get('trackName') or '') if isinstance(_song2, dict) else ''
                    _pure2 = str((_song2 or {}).get('trackName') or '') if isinstance(_song2, dict) else _match2
                elif source == 'kugou':
                    _fn2 = str((_song2 or {}).get('filename') or (_song2 or {}).get('match_name') or '') if isinstance(_song2, dict) else ''
                    _ps2 = re.split(r'\s+-\s+', _fn2, maxsplit=1)
                    _pure2 = str(_ps2[1] if len(_ps2) == 2 else _fn2).strip()
                    _match2 = str((_song2 or {}).get('match_name') or _fn2) if isinstance(_song2, dict) else _fn2
                elif source == 'kuwo':
                    _match2 = str((_song2 or {}).get('name') or (_song2 or {}).get('songname') or '') if isinstance(_song2, dict) else ''
                    _pure2 = _match2
                else:
                    _match2, _pure2 = '', ''
                _alt = {'ok': True, 'source': source, 'source_name': source_name,
                        'match': _match2, 'query': _q2, 'score': round(float(_sc2 or 0.0), 1),
                        'song_name': _pure2,
                        'name_ns': ((_song2 or {}).get('name_ns') if isinstance(_song2, dict) else None),
                        'has_time': True, 'lines': _lines2, 'time_ok': bool(_okv2),
                        'auto_offset': round(float(_off2 or 0.0), 2), 'alt_rank': len(_alts_out) + 1}
                if source == 'netease' and isinstance(_song2, dict) and _song2.get('id'):
                    _alt['song_id'] = _song2.get('id')
                if _unrel2:
                    _alt['asr_lang_mismatch'] = True
                    _alt['asr_unreliable_reason'] = _uwhy2
                try:
                    if _rf2:
                        _alt.update(dict(_rf2))
                    if _rn2:
                        _alt['align_note'] = _rn2
                    elif len(_lines2) < _orig_n2 - 2:
                        _alt['seg_fitted'] = True
                except Exception:
                    pass
                _alts_out.append(_alt)
            if _alts_out:
                res['_lw_alts'] = _alts_out
        except Exception:
            pass
    return res


def _match_netease(item, queries, align=True, want_alts=False):
    pool = {}
    best_rk = {}
    qs_ne = list(queries[:8])
    pre_search = {}
    if qs_ne:
        try:
            from concurrent.futures import ThreadPoolExecutor as _TPE_ne
            def _do_ne(q_):
                try:
                    return (ne_search(q_, limit=20), None)
                except Exception as e_:
                    return (None, e_)
            with _TPE_ne(max_workers=min(6, len(qs_ne)), thread_name_prefix='ne-srch') as _ex_ne:
                _res_ne = list(_ex_ne.map(_do_ne, qs_ne))
            # 按原始 query 位置直接对齐结果（不弹栈，重复 query 位置各自对应），合入顺序与串行完全一致
            pre_search = {'__pairs__': list(_res_ne)}
        except Exception:
            pre_search = {}
    _pre_pairs = pre_search.get('__pairs__')
    for _pi_ne, q in enumerate(qs_ne):
        if _pre_pairs is not None and _pi_ne < len(_pre_pairs):
            songs, se_err = _pre_pairs[_pi_ne]
            if se_err is not None:
                app.log('ne search failed:', q, repr(se_err)[:100])
                continue
        else:
            try:
                songs = ne_search(q, limit=20)
            except Exception as e:
                app.log('ne search failed:', q, repr(e)[:100])
                continue
        for rk, song in enumerate(songs):
            sid = song.get('id')
            if not sid:
                continue
            s_copy = dict(song)
            if rk < best_rk.get(sid, 999):
                best_rk[sid] = rk
            s_copy['_rk'] = best_rk.get(sid, rk)
            sc = _score(s_copy, item, q, queries[:6])
            if sid not in pool or sc > pool[sid][0]:
                pool[sid] = (sc, s_copy, q)
        # 有极高置信候选（高分且命中歌手）才提前停止，避免第一页全是错歌
        top_sc = max((v[0] for v in pool.values()), default=0)
        if top_sc >= 98 and len(pool) >= 5:
            break
    cands = sorted(pool.values(), key=lambda x: x[0], reverse=True)
    if not cands or (cands[0][0] < 24 and len(_asr_text_lines(item)) < 2):
        return None
    return _pick_best_timed_candidate(
        cands, item, queries, 'netease', '网易云音乐',
        lambda s: parse_lrc(ne_lyric(s.get('id'))), min_score=20, top_n=8, align=align, want_alts=want_alts)


# ----------------------------------------------------------------------------
# 自动对轴：把 LRC 行起始时间与音频能量起音点做互相关，找出整体偏移
# ----------------------------------------------------------------------------
_FLUX_CACHE = {}
_FLUX_FAIL = {}
_FLUX_LOCK = threading.Lock()
_ALIGN_VER = 1


def _cached_flux(item):
    key = item.get('key') or item.get('bvid') or ''
    with _FLUX_LOCK:
        ent = _FLUX_CACHE.get(key)
        if ent and time.time() - ent[0] < 1800:
            return ent[1]
    return None


def _audio_flux(item):
    """获取歌曲音频 20Hz 能量起音包络（0.05s 一格）；优先用本地已缓存音频，零下载。"""
    key = item.get('key') or item.get('bvid') or ''
    with _FLUX_LOCK:
        ent = _FLUX_CACHE.get(key)
        if ent and time.time() - ent[0] < 1800:
            return ent[1]
        if _FLUX_FAIL.get(key) and time.time() - _FLUX_FAIL[key] < 60:
            return None
    src_path = None
    try:
        import cache_media as cm
        src_path = cm.local_audio_path(key) if key else None
    except Exception:
        src_path = None
    headers = []
    if not src_path:
        try:
            pu = app.fetch_playurl(item)
            urls = (pu or {}).get('urls') or []
            src_path = urls[0] if urls else None
            if src_path and src_path.startswith('http'):
                headers = ['-headers', 'Referer: https://www.bilibili.com/\r\nUser-Agent: %s\r\n' % UA]
        except Exception as e:
            app.log('audio align playurl failed:', repr(e)[:80])
            with _FLUX_LOCK:
                _FLUX_FAIL[key] = time.time()
            return None
    if not src_path:
        with _FLUX_LOCK:
            _FLUX_FAIL[key] = time.time()
        return None
    try:
        import karaoke as km
        ff = km.find_ffmpeg()
    except Exception:
        ff = None
    if not ff:
        return None
    cmd = [ff, '-nostdin', '-v', 'error'] + headers + [
        '-i', src_path, '-t', '420', '-vn', '-ac', '1', '-ar', '8000', '-f', 's16le', 'pipe:1']
    try:
        pr = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=22)
        raw = pr.stdout or b''
    except Exception as e:
        app.log('audio align decode failed:', repr(e)[:80])
        return None
    if len(raw) < 80000:
        return None
    arr = array.array('h')
    try:
        arr.frombytes(raw[:len(raw) // 2 * 2])
    except Exception:
        return None
    n = len(arr)
    frame = 400  # 50ms @ 8000Hz
    nf = n // frame
    env = [0.0] * nf
    for i in range(nf):
        seg = arr[i * frame:(i + 1) * frame]
        # 平方均值再开方（RMS 能量），比绝对均值对鼓点/人声起音更敏感
        s = 0
        for v in seg[::2]:
            s += v * v
        env[i] = (s / (len(seg[::2]) or 1)) ** 0.5
    # 平滑 2 帧并取正向能量跃升作为起音强度
    flux = [0.0] * nf
    for i in range(3, nf):
        prev = max(env[i - 1], env[i - 2], env[i - 3])
        flux[i] = max(0.0, env[i] - prev)
    avg_flux = sum(flux) / max(1, len(flux))
    flux_pack = (flux, avg_flux, 0.05)
    with _FLUX_LOCK:
        if len(_FLUX_CACHE) > 40:
            for k in list(_FLUX_CACHE.keys())[:10]:
                _FLUX_CACHE.pop(k, None)
        _FLUX_CACHE[key] = (time.time(), flux_pack)
    return flux_pack


def _flux_at(flux_pack, t):
    flux, _avg, dt = flux_pack
    idx = int(round(float(t) / dt))
    if idx < 0 or idx >= len(flux):
        return 0.0
    # 允许起音落在标签前后 ±80ms 窗口内取峰值
    lo, hi = max(0, idx - 1), min(len(flux), idx + 2)
    return max(flux[lo:hi])


def _best_shift_for_flux(lines, flux_pack, dur):
    ts = []
    prev_t = 0.0
    for x in lines:
        t = float(x[0])
        w = 1.0 + min(2.0, max(0.0, (t - prev_t) - 0.4) * 0.5)
        ts.append((t, w))
        prev_t = t
    if len(ts) < 6:
        return 0.0, 0.0, 0.0
    if len(ts) > 150:
        step = len(ts) / 150.0
        ts = [ts[int(i * step)] for i in range(150)]
    first_t, last_t = ts[0][0], max(x[0] for x in ts)
    lo = max(-40.0, 0.3 - first_t)
    hi = min(120.0, (dur - last_t + 8.0) if dur > 30 else 120.0)
    if hi <= lo:
        return 0.0, 0.0, 0.0
    wsum = sum(w for _, w in ts) or 1.0
    avg = flux_pack[1] or 1e-6

    def score(s):
        return sum(_flux_at(flux_pack, t + s) * w for t, w in ts) / (wsum * avg)

    base_s = score(0.0)
    best_s = 0.0
    best_sc = base_s
    total = 0.0
    cnt = 0
    s = lo
    while s <= hi + 1e-6:
        sc = score(s)
        total += sc
        cnt += 1
        if sc > best_sc:
            best_sc = sc
            best_s = s
        s += 0.1
    # 在最佳粗网格附近 ±0.25s 用 0.05s 细搜
    fine_base = best_s
    for k in range(-5, 6):
        s = fine_base + k * 0.05
        sc = score(s)
        if sc > best_sc:
            best_sc = sc
            best_s = s
    mean_sc = total / max(1, cnt)
    return round(best_s, 2), best_sc, max(mean_sc, base_s, 1e-6)


def _apply_shift_lines(lines, delta):
    out = []
    for x in lines:
        nx = list(x)
        nx[0] = round(max(0.0, float(x[0]) + delta), 2)
        out.append(nx)
    # 多个行被截断到 0 时按原顺序保留 0.3s 最小间隔
    for i in range(1, len(out)):
        if out[i][0] < out[i - 1][0] + 0.05:
            out[i][0] = round(out[i - 1][0] + 0.05, 2)
    return out


def _crop_shifted_lines(lines, delta, dur):
    """把歌词整体平移 delta 后裁剪到 [0, dur] 窗口（保留紧贴起点前 3 秒内的一句作开头过渡）。"""
    pre_keep_t = None
    for x in lines:
        t2 = float(x[0]) + delta
        if -3.0 <= t2 < 0.0 and (pre_keep_t is None or t2 > pre_keep_t):
            pre_keep_t = t2
    out = []
    for x in lines:
        t2 = float(x[0]) + delta
        if 0.0 <= t2 <= dur - 0.1:
            nx = list(x)
            nx[0] = round(t2, 2)
            out.append(nx)
    if pre_keep_t is not None and (not out or out[0][0] > 2.5):
        for x in reversed(lines):
            t2 = float(x[0]) + delta
            if abs(t2 - pre_keep_t) < 0.01:
                nx = list(x)
                nx[0] = 0.15
                out.insert(0, nx)
                break
    clean = []
    for nx in out:
        if clean and nx[0] < clean[-1][0] + 0.06:
            continue
        clean.append(nx)
    return clean


def _fit_segment_lines(lines, dur, pack):
    """把长歌完整版时间轴平移 delta 后裁剪到 [0, dur] 窗口，返回 (裁剪后行, delta, rel_score) 或 (None, 0, 0)。"""
    if not lines or not pack or not dur or dur < 16:
        return None, 0.0, 0.0
    try:
        anchors = []
        prev_t = 0.0
        for x in lines:
            t = float(x[0])
            w = 1.0 + min(2.0, max(0.0, (t - prev_t) - 0.4) * 0.5)
            anchors.append((t, w))
            prev_t = t
        anchors = [(t, w) for t, w in anchors if t >= 0 and w > 0]
        if len(anchors) < 8:
            return None, 0.0, 0.0
        if len(anchors) > 140:
            st = len(anchors) / 140.0
            anchors = [anchors[int(i * st)] for i in range(140)]
        last_t = max(a[0] for a in anchors)
        first_t = anchors[0][0]
        avg_flux = pack[1] or 1e-6

        d_lo = -(last_t - dur * 0.2) - 20.0
        d_hi = min(120.0, max(20.0, dur - first_t + 15.0))
        if d_hi <= d_lo:
            return None, 0.0, 0.0

        def score_at(delta):
            sc = 0.0
            n_in = 0
            for t, w in anchors:
                tt = t + delta
                if -1.5 <= tt <= dur + 1.5:
                    if 0.0 <= tt <= dur:
                        n_in += 1
                    sc += _flux_at(pack, tt) * w
            return sc, n_in

        best_sc, best_d, best_n = -1.0, 0.0, 0
        total_sc, cnt = 0.0, 0
        d = d_lo
        while d <= d_hi + 1e-6:
            sc, n_in = score_at(d)
            total_sc += sc
            cnt += 1
            if n_in >= 4 and sc > best_sc:
                best_sc, best_d, best_n = sc, d, n_in
            d += 0.25
        if cnt < 4 or best_sc <= 0:
            return None, 0.0, 0.0
        mean_sc = total_sc / cnt
        gain = best_sc / max(1e-6, mean_sc)
        if gain < 1.18:
            return None, 0.0, 0.0
        for k in range(-7, 8):
            dd = best_d + k * 0.05
            sc, n_in = score_at(dd)
            if n_in >= 4 and sc > best_sc:
                best_sc, best_d, best_n = sc, dd, n_in
        best_d = round(best_d, 2)
        gain = max(gain, best_sc / max(1e-6, mean_sc))

        # 裁剪到 [0, dur]：保留窗口内行；只额外保留紧贴片段起点前 3 秒内的一句作为开头过渡
        clean = _crop_shifted_lines(lines, best_d, dur)
        ok_v, _why = _validate_lines(clean, dur, True)
        if not ok_v or len(clean) < 4:
            return None, 0.0, 0.0
        rel = max(0.0, min(25.0, (gain - 1.0) * 45.0))
        return clean, best_d, rel
    except Exception as e:
        app.log('segment fit error:', repr(e)[:120])
        return None, 0.0, 0.0


def _auto_align_with_audio(lines, item, dur):
    """返回 (lines_or_None, applied_offset, ok_v, flux_ratio_score)。None 表示音频不可用。"""
    # 已有本机识别结果时，用它同时做「候选歌词文本核对」和偏移定位（最准，且不需要下载解码音频）
    asr_lines = _asr_text_lines(item)
    if len(asr_lines) >= 2:
        ratio, _avg, asr_off = _asr_match_info(lines, asr_lines)
        if ratio < 0.10:
            return None, 0.0, False, 0.0
        # 弱文本重合（如英文模型转写日文歌产生的谐音英文）不可用来整体平移歌词轴
        if ratio >= 0.40 and asr_off is not None and abs(asr_off) <= 10.0:
            seg = _crop_shifted_lines(lines, asr_off, dur)
            # 若按识别窗口裁剪丢掉超过 35% 原词（常见于不完整的部分 ASR 覆盖），改为整体平移保留全部原词
            if len(seg) < max(5, int(len(lines) * 0.65)) and len(lines) >= 5:
                _sh = _apply_shift_lines(lines, asr_off)
                seg = [[max(0.1, min(dur - 0.2, float(r[0]))), r[1]] for r in _sh]
            ok_s, _ = _validate_lines(seg, dur, True)
            if ok_s and len(seg) >= 4:
                return seg, asr_off, True, min(25.0, ratio * 30.0)
    pack = _audio_flux(item)
    if not pack:
        return None, 0.0, False, None
    ok_before, _ = _validate_lines(lines, dur, True)
    best_s, best_sc, ref_sc = _best_shift_for_flux(lines, pack, dur)
    gain = best_sc / max(1e-6, ref_sc)
    applied = 0.0
    cand_lines = lines
    # 起音互相关容易被鼓点/前奏误导：只对原本时间轴就不合格的 LRC 做偏移，且要求偏移后通过结构校验；
    # 原本时间轴已合格的 LRC 保持原轴不硬拉（用户手调偏移只作用于 ktvOffset，不与此叠加）。
    if not ok_before and abs(best_s) >= 0.45 and abs(best_s) <= max(12.0, dur * 0.15) and gain >= 1.30:
        cand_lines_s = _apply_shift_lines(lines, best_s)
        ok_after, _ = _validate_lines(cand_lines_s, dur, True)
        if ok_after:
            cand_lines = cand_lines_s
            applied = best_s
            ok_before = True
    # 再做一次结构兜底：时间轴仍超出曲目范围且偏移量小无法解释时，按首尾跨度贴边校正
    if dur > 30 and not ok_before and abs(applied) < 0.01:
        shifted = _apply_shift_lines(lines, 0)
        f0, l0 = shifted[0][0], shifted[-1][0]
        if l0 > dur * 1.12 and (l0 - f0) <= dur * 1.1:
            delta = (dur * 0.92) - l0
            shifted2 = _apply_shift_lines(shifted, delta)
            ok2, _ = _validate_lines(shifted2, dur, True)
            if ok2 and abs(delta) >= 0.5:
                cand_lines, applied, ok_before = shifted2, round(delta, 2), True
    # 长歌词适配被截短的片段：在完整版时间轴上滑动窗口找与片段音频起音最吻合的位置，裁去片段外歌词
    if dur > 30 and not ok_before:
        seg_lines, seg_delta, seg_rel = _fit_segment_lines(lines, dur, pack)
        if seg_lines is not None:
            return seg_lines, seg_delta, True, seg_rel
    # 给排序用的相关性参考分（0..~25）
    rel = max(0.0, min(25.0, (best_sc / max(1e-6, ref_sc) - 1.0) * 40.0))
    return cand_lines, applied, ok_before, rel


# ----------------------------------------------------------------------------
# 对外入口
# ----------------------------------------------------------------------------
def _safe_key(key):
    return re.sub(r'[^0-9A-Za-z_\-]', '_', key or 'x')


import contextlib as _contextlib


def _gpu_heavy_slot(task_name, kind='asr', timeout=180):
    """进入全局 GPU 重型任务唯一槽位（moni_log.GpuGuard，同线程可重入）；异常时退化为空上下文。"""
    try:
        import moni_log as _ml
        return _ml.gpu_slot(task_name, kind=kind, timeout=timeout)
    except Exception:
        return _contextlib.nullcontext()


def _ml_log(kind, name, detail='', duration_ms=0, files=None, status='ok'):
    try:
        import moni_log as _ml
        _ml.log_event(kind, name, detail=detail, duration_ms=duration_ms, files=files, status=status)
    except Exception:
        pass


def _ml_art(art_type, key, title, file_paths, lines_count=0, extra=None):
    try:
        import moni_log as _ml
        _ml.record_artifact(art_type, key, title, file_paths, lines_count=lines_count, extra=extra)
    except Exception:
        pass


def _cache_path(key):
    return os.path.join(LYRIC_DIR, _safe_key(key) + '.json')


def _read_cache(key):
    with _LOCK:
        if key in _MEM:
            data = _MEM[key]
            if isinstance(data, dict) and isinstance(data.get('lines'), list):
                _ensure_phonetics_synced(data)
            return data
    try:
        with open(_cache_path(key), 'r', encoding='utf-8') as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get('lines'), list):
            old_pv = data.get('phon_ver')
            _ensure_phonetics_synced(data)
            if data.get('phon_ver') != old_pv and data.get('lyric_ver') == LYRIC_CACHE_VER:
                try:
                    import threading as _thr2
                    tmp_p = _cache_path(key) + '.phon.tmp.%d.%d.%d' % (os.getpid(), _thr2.get_ident(), time.time_ns())
                    try:
                        with open(tmp_p, 'w', encoding='utf-8') as wf:
                            json.dump(data, wf, ensure_ascii=False)
                        os.replace(tmp_p, _cache_path(key))
                    except Exception:
                        try:
                            if os.path.isfile(tmp_p):
                                os.remove(tmp_p)
                        except Exception:
                            pass
                        raise
                except Exception:
                    pass
        with _LOCK:
            _MEM[key] = data
        return data
    except Exception:
        return None


def _asr_newer(key):
    """lyrics/<key>.asr.json 是否比歌词缓存 lyrics/<key>.json 更新"""
    try:
        a = os.path.join(LYRIC_DIR, _safe_key(key) + '.asr.json')
        c = _cache_path(key)
        return os.path.getmtime(a) > os.path.getmtime(c) + 0.01
    except Exception:
        return False


# ----------------------------------------------------------------------------
# W53：手动覆盖固化保护作用域
# 用户手动点击任意歌词生成/选源/重打轴入口时，允许绕过 P0 固化锁真正生成新歌词供当前会话显示；
# 但作用域内对「已固化（confirmed_by_user）/手动对轴（manual_aligned）」缓存的写入一律拒绝，
# 固化缓存文件保持原样（下次重播仍命中固化歌词）；只有用户再次显式「固化」
# （confirm_lyrics 写入 confirmed_by_user=True）才覆盖固化缓存。
# ----------------------------------------------------------------------------
_MO_LOCK = threading.RLock()
_MO_KEYS = {}


def _is_solidified_cache(cur):
    """缓存是否为用户固化（confirmed_by_user）或手动对轴（manual_aligned）的权威歌词缓存。"""
    return bool(isinstance(cur, dict) and cur.get('lines')
                and (cur.get('confirmed_by_user') or cur.get('manual_aligned')))


def manual_override_enter(key):
    """进入手动覆盖作用域（按 key 计数，可跨同 key 子线程生效；可嵌套）。"""
    k = str(key or '')
    if not k:
        return False
    with _MO_LOCK:
        _MO_KEYS[k] = int(_MO_KEYS.get(k, 0)) + 1
    return True


def manual_override_exit(key):
    """退出手动覆盖作用域。"""
    k = str(key or '')
    if not k:
        return False
    with _MO_LOCK:
        n = int(_MO_KEYS.get(k, 0)) - 1
        if n > 0:
            _MO_KEYS[k] = n
        else:
            _MO_KEYS.pop(k, None)
    return True


def manual_override_active(key):
    """当前 key 是否处于手动覆盖作用域内。"""
    k = str(key or '')
    with _MO_LOCK:
        return bool(k and _MO_KEYS.get(k, 0) > 0)


class manual_override_scope(object):
    """with lyrics.manual_override_scope(key): ... 手动覆盖作用域（作用域内不覆盖已固化缓存）。"""

    def __init__(self, key):
        self.key = str(key or '')

    def __enter__(self):
        manual_override_enter(self.key)
        return self

    def __exit__(self, exc_type, exc, tb):
        manual_override_exit(self.key)
        return False


def _write_cache(key, data, expected_gen=None):
    try:
        import lyric_task_manager as _ltm
        _blk_w, _why_w = _ltm.should_block_write(key, data, expected_gen=expected_gen)
        if _blk_w:
            _ltm.note_blocked_write(_why_w, where='cache')
            app.log('lyric cache write blocked by task guard:', key, _why_w)
            return False
        if isinstance(data, dict) and '_task_gen' in data:
            data = dict(data)
            data.pop('_task_gen', None)
    except ImportError:
        pass
    except Exception:
        pass
    # W53：手动覆盖作用域内绝不覆盖已固化/手动对轴的权威缓存（仅显式固化写入 confirmed_by_user=True 除外）
    try:
        if manual_override_active(key) and not (isinstance(data, dict) and data.get('confirmed_by_user')):
            if _is_solidified_cache(_read_cache(key)):
                try:
                    app.log('lyric cache write skipped (W53 manual override preserves solidified):', key)
                except Exception:
                    pass
                return False
    except Exception:
        pass
    with _LOCK:
        _MEM[key] = data
    try:
        import threading as _thr
        _tmp_suffix = '.tmp.%d.%d.%d' % (os.getpid(), _thr.get_ident(), time.time_ns())
        tmp = _cache_path(key) + _tmp_suffix
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False)
                try:
                    f.flush()
                except Exception:
                    pass
            os.replace(tmp, _cache_path(key))
        except Exception:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            raise
        try:
            d = data if isinstance(data, dict) else {}
            lines = d.get('lines') or []
            if lines:
                title_s = str(d.get('title') or d.get('match') or key)
                _ml_art('lyric', key, title_s, [_cache_path(key)], lines_count=len(lines),
                        extra={'source': d.get('source') or '', 'label': d.get('source_name') or '',
                               'manual_aligned': bool(d.get('manual_aligned'))})
        except Exception:
            pass
        return True
    except Exception:
        return False


# ----------------------------------------------------------------------------
# 多源 Provider（B 站 / 网易云 / LRCLIB / 酷狗 / 咪咕 / 本机 ASR）
# ----------------------------------------------------------------------------
_CREDIT_LINE_RE = re.compile(
    r'^(?:(?:作词|作曲|编曲|作词作曲|词|曲|词曲|混音|母带|录音|录音师|录音室|混音师|母带师|和声|和声编写|制作人|制作助理|制作公司|制作|监制|出品人?|出品公司|发行公司|发行|统筹|企划|企划统筹|策划|宣推|宣推统筹|宣推团队|宣发|宣发统筹|宣传|推广|营销|艺人统筹|封面|海报|设计|文案|出品|OP|SP|吉他|贝斯|鼓手|鼓|钢琴|键盘|笛子|二胡|古筝|制谱|乐谱|指挥|乐队|乐团|合唱|弦乐|管弦|配器|演奏|演唱|人声|后期|混音室|录音棚|插画|曲绘|视觉|PV|协力|协力制作|特别感谢|版权|未经许可|本歌曲来自|本字幕由|本视频由|作詞|編曲|詞曲|詞|製作人?|製作助理|製作公司|監製|發行公司|發行|統籌|企劃|宣傳|推廣|行銷|封面|海報|設計|文案|出品人?|出品公司|吉他|貝斯|鼓手|鋼琴|鍵盤|笛子|二胡|古箏|製譜|樂譜|指揮|樂隊|樂團|合唱|弦樂|管弦|配器|演奏|演唱|人聲|後期|混音室|錄音棚|插畫|曲繪|視覺|協力|特別感謝|版權|未經許可)\s*(?:[A-Za-z][A-Za-z /&.()\-]{0,28})?\s*[:：]|'
    r'.*(?:本字幕由|AI语音识别技术生成|AI技术生成|智能字幕由|TME\s*AI生成|AI歌词生成|智慧大狗|未经著作权人许可|正版授权|未经授权|优优独播剧场|продолжение\s+следует|to\s+be\s+continued).*)',
    re.I)
_CREDIT_LINE2_RE = re.compile(
    r'^(?:(?:作曲|作词|编曲|制作人|混音|母带|录音|乐队|指挥|演奏|演唱|制谱|曲绘|插画|视觉|统筹|企划|宣推|发行|出品|版权)\s+[A-Za-z][A-Za-z /&.()\-]{0,32}\s*[:：]?)',
    re.I)
_CREDIT_DASH_RE = re.compile(
    r'^\s*(?:lyrics?|words?|music|composed?|arranged?|written|produced?|mixed?|master(?:ing)?|vocals?|record(?:ed|ing)?|translator|translated|subtitles?)\s*(?:by)?\s*[-–—:：]\s*\S',
    re.I)
# W90：整行括号内间奏/前奏/尾奏标记（不是唱词）
_BRACKET_META_LINE_RE = re.compile(
    r'^\s*[（(\[【]\s*(?:间奏|前奏|尾奏|间奏音乐|纯音乐|音乐|伴奏|music|instrumental|interlude|intro|outro|applause|掌声)\s*[）)\]】]\s*$', re.I)
_CREDIT_ROLE_RE = re.compile(
    r'作曲|作词|编曲|制作|混音|母带|录音|乐队|乐团|合唱|指挥|演奏|演唱|制谱|曲绘|插画|视觉|统筹|企划|宣推|宣发|宣传|推广|营销|发行|出品|版权|顾问|'
    r'尺八|筝|琵琶|二胡|笛|箫|唢呐|扬琴|马头琴|钢琴|小提琴|中提琴|大提琴|吉他|贝斯|鼓|键盘|弦乐|管弦|配器|后期|美术|设计|封面|海报|文案|监制|策划|协力|感谢|'
    r'歌手|cover\s*by|人声|和声|合成器|现场|programming|engineer|composer|lyricist|arranger|producer|mix|master|recording|vocals?|orchestra|choir|conductor|copyist|'
    r'guitar|bass|drums|piano|keyboard|shakuhachi|koto|erhu|guzheng|pipa|flute|violin|cello|viola|synthesizer|language\s*consultant|studio|soundtrack|'
    r'原唱|原曲|翻唱|填词|粤语词|国语词|粤语填词|国语填词|粤语改编|国语改编|日语词|英语词|韩语词|方言词|改编词|中文词|英文词|字幕|音乐总监|音响总监|舞台总监|总监|打击乐|弹拨儿|和音|合音|PGM|Program|Programmer|音频编辑|舞美|舞蹈|灯光|摄影|厂牌|专辑介绍|故事背景|调教|'
    r'合声|合声编写|主唱|副唱|男声|女声|合作艺人|翻译|美工|视频|特别鸣谢|鸣谢|编/混|配唱|曲改编|戏腔念白|编唱|编舞|'
    r'作詞|編曲|詞曲|製作|監製|發行|出品|錄音|混音|母帶|和聲|鋼琴|吉他|貝斯|弦樂|管弦|配器|演奏|人聲|後期|封面|設計|文案|統籌|企劃|宣傳|推廣|版權|特別感謝|製作人|鍵盤|古箏|樂隊|樂團|樂譜|製譜|曲繪|插畫|視覺|協力|指揮|演唱|錄音室|混音室|錄音棚|未經許可|\bOP\b|\bSP\b', re.I)
# W90-Iter2：英文制作署名不带破折号（Produced by X / Mixed by X / Strings Arranged & Conducted by X）与韩文字幕署名（한글자막 by X）
_CREDIT_BY_RE = re.compile(
    r'^\s*(?:[A-Za-z]+\s+){0,3}(?:produced|mixed|mastered|engineered|recorded|arranged|conducted|composed|written|translated|adapted|performed|directed|remixed)\b[^,;]{0,40}?\bby\s+\S', re.I)
_CREDIT_SUB_KOR_RE = re.compile(r'^\s*(?:[\uac00-\ud7af]{0,8}(?:자막|번역|자막\s*제작))\s*(?:by\b|[:：]|제작)', re.I)


def _is_credit_line(txt):
    """是否制作名单/版权/演职员行（中英混排、任意角色：作曲 Composer：…、尺八 Shakuhachi：…）。"""
    t = str(txt or '').strip()
    if not t:
        return True
    if _CREDIT_LINE_RE.match(t) or _CREDIT_LINE2_RE.match(t):
        return True
    # W90：英文「Lyrics By – X / Music By – X / 字幕by X」与整行括号间奏标记
    if _CREDIT_DASH_RE.match(t):
        return True
    if re.match(r'^\s*字幕\s*(?:by(?![A-Za-z])|[:：]|由)', t, re.I):
        return True
    # W90-Iter2：英文「Produced by / Mixed by / Strings Arranged & Conducted by」与韩文「한글자막 by」
    if _CREDIT_BY_RE.match(t) or _CREDIT_SUB_KOR_RE.match(t):
        return True
    if _BRACKET_META_LINE_RE.match(t):
        return True
    m = re.match(r'^([^：:]{1,48})[:：]', t)
    if m and _CREDIT_ROLE_RE.search(m.group(1)):
        return True
    return False


_KUGOU_BAD_RE = re.compile(r'伴奏|纯音乐|卡拉OK|无人声', re.I)
_KUGOU_MILD_RE = re.compile(r'KTV|DJ|串烧|铃声|剪辑|片段|古筝|八音盒', re.I)
_OTHER_VER_RE = re.compile(r'粤语翻唱|国语翻唱|中文翻唱|中文填词|粤语版|国语版|中文版|粤语填词|古筝版|八音盒版')
_OTHER_VER_OK_RE = re.compile(r'粤语|国语|中文|翻唱自|中文版|古筝|八音盒')
_PROBE_CACHE = {}


def _http_bytes(url, headers=None, timeout=10):
    h = {'User-Agent': UA, 'Accept': '*/*'}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _http_json_any(url, headers=None, timeout=10):
    return json.loads(_http_bytes(url, headers, timeout).decode('utf-8', 'replace'))


_MULTI_PAGE_TOTAL_HINT = 1800.0


def _multi_page_hint(item):
    """条目是否带多P/合集线索（只读 item 字段，不联网）。"""
    it = item if isinstance(item, dict) else {}

    def _i(v):
        try:
            return int(float(v or 0))
        except Exception:
            return 0

    if _i(it.get('page')) > 1 or _i(it.get('pages_count')) > 1:
        return True
    key = str(it.get('key') or it.get('bvid') or '')
    m = re.search(r'#p(\d+)', key, re.I)
    if m and int(m.group(1)) > 1:
        return True
    for k in ('pages', 'part_list', 'parts'):
        v = it.get(k)
        if isinstance(v, (list, tuple)) and len(v) > 1:
            return True
    return False


def _dur_from_pages(item):
    """分P列表里「当前页」的时长（page_duration 缺失时的兜底，如只带 pages 列表的收藏/导入条目）。"""
    it = item if isinstance(item, dict) else {}
    try:
        pno = int(float(it.get('page') or 1))
    except Exception:
        pno = 1
    for k in ('pages', 'part_list', 'parts'):
        lst = it.get(k)
        if not isinstance(lst, (list, tuple)) or not lst:
            continue
        idx = (pno - 1) if 0 <= (pno - 1) < len(lst) else 0
        pg = lst[idx]
        try:
            v = float((pg or {}).get('duration') or 0) if isinstance(pg, dict) else 0.0
        except Exception:
            v = 0.0
        if v > 5.0:
            return v
    return 0.0


def _dur_probe(item):
    """解析本曲有效时长，返回 (duration, source)。

    duration<=5 表示「时长不可信/未知」：调用方跳过覆盖率门槛，避免拿多P/合集总时长把好歌词判死。
    取值优先级：duration_unknown 标记 > 分P原生长度字段 > 分P列表当前页 > lyric_covfix 统一解析 > duration/dur 兜底。
    """
    it = item if isinstance(item, dict) else {}
    if it.get('duration_unknown'):
        return 0.0, 'duration_unknown'
    for k in ('page_duration', 'part_duration', 'p_duration'):
        try:
            v = float(it.get(k) or 0)
        except Exception:
            v = 0.0
        if v > 5.0:
            return v, k
    v = _dur_from_pages(it)
    if v > 5.0:
        return v, 'pages[%s].duration' % (it.get('page') or 1)
    pdd = None
    try:
        import lyric_covfix as _lcf_d
        pdd = _lcf_d.page_duration_of(it)
    except Exception:
        pdd = None
    if pdd is not None:
        try:
            pdd = float(pdd)
        except Exception:
            pdd = 0.0
        if pdd > 5.0:
            plain = 0.0
            try:
                plain = float(it.get('duration') or it.get('dur') or 0)
            except Exception:
                plain = 0.0
            # 与 item.duration 等值说明这是「整条视频时长」而非分P字段，来源仍记为 duration（不给每首歌加提示）
            if plain > 5.0 and abs(pdd - plain) < 1.0:
                return pdd, 'duration'
            return pdd, 'lyric_covfix.page_duration_of'
        if pdd == 0.0:
            return 0.0, 'untrusted_collection_total'
    raw = it.get('duration') or it.get('dur') or 0
    dur = 0.0
    try:
        dur = float(raw)
    except Exception:
        dur = 0.0
    if dur <= 5.0 and isinstance(raw, str) and ':' in raw:
        try:
            out = 0.0
            for p in [float(x) for x in raw.split(':')]:
                out = out * 60 + p
            dur = out
        except Exception:
            dur = 0.0
    if dur <= 5.0:
        return 0.0, ('none' if not raw else 'unparsable')
    # 多P/合集条目上的 duration 可能是合集总时长（远超单曲时长）→ 按「不可信」处理（返回 0 跳过覆盖门槛）
    try:
        import lyric_covfix as _lcf_t
        if _lcf_t.duration_looks_like_collection_total(it):
            return 0.0, 'untrusted_collection_total'
    except Exception:
        pass
    if dur > _MULTI_PAGE_TOTAL_HINT and _multi_page_hint(it):
        return 0.0, 'untrusted_multi_page_total'
    return dur, 'duration'


def _it_dur(item):
    # W-COV：分P曲目优先用当前分P时长(page_duration)；误把合集总时长当本曲时长的旧 item 返回 0(视为未知)，避免覆盖门槛全错
    # W60：字段兜底与来源解析集中在 _dur_probe，便于 align_note/日志排查「时长取错」类误拒
    return _dur_probe(item)[0]


def _dur_note(item):
    """本曲时长与来源的排查注释；只在「非默认来源 / 时长不可信」时返回，避免给每首歌都加提示。"""
    dur, src = _dur_probe(item)
    if not src or src == 'duration':
        return ''
    if dur <= 5.0:
        return '本曲时长未知（来源 %s），覆盖率门槛已跳过' % src
    return '本曲时长取分P字段 %.1fs（来源 %s）' % (dur, src)


_GENERIC_TAG_RE = re.compile(r'^(音乐|歌曲|动漫歌曲|动漫|二次元|ACG|纯音乐|伴奏|BGM|翻唱|翻弹|改编|乐器|钢琴|轻音乐|中文|中文歌|日文|日语|日语歌|英文|欧美|日系|国语|流行|电音|电子|古风|国风|MV|mv|cover|Cover|vtuber|vtb|vup|虚拟up主|kksk|摇滚|摇滚乐|摇滚版|金属|重型|热血|高燃|燃向|好听|超好听|好听哭|独奏|合奏|乐器|弹奏|演奏|练琴|练习|经典|唯美|完整|完整版|完美|慢速版|改编版|版|声优|歌手|唱见|舞见|乐队|乐团|组合|练习生|艺人)$', re.I)
# 注意：标题单独带「BGM」（如游戏预告片BGM/背景BGM）不代表无人声，只有明确纯音乐/器乐/伴奏词才进标题判定
_INST_TITLE_RE = re.compile(r'纯音乐|无人声|无唱词|纯享音乐|伴奏|instrumental|off\s*vocal|卡拉\s*OK|karaoke|轻音乐|八音盒|翻弹|钢琴曲|钢琴独奏|钢琴谱|乐谱|像素|8\s*-?\s*bit|インスト|カラオケ|演奏版|纯曲|(?<![A-Za-z])arrange(?![A-Za-z])|东方风', re.I)
_INST_TNAME_RE = re.compile(r'演奏|纯音乐|器乐|钢琴|纯享|伴奏', re.I)
_VOCAL_TNAME_RE = re.compile(r'翻唱|演唱|歌ってみた|唱见|人声', re.I)
_VOCAL_TITLE_RE = re.compile(r'弹唱|演唱|翻唱|人声|唱了一首|开口唱|歌手|翻唱版|中文版|中文填词|粤语版|国语版|主题歌|歌ってみた|covered\s+by|(?<![A-Za-z])cover(?![A-Za-z])', re.I)
# 真实演唱动作词（不把标题末尾「歌手/曲名歌手」里的裸“歌手”二字当人声证据，防止 Arrange 器乐标题被误判有人声）
_VOCAL_ACT_TITLE_RE = re.compile(r'弹唱|演唱|翻唱|人声|唱了一首|开口唱|翻唱版|中文版|中文填词|粤语版|国语版|主题歌|歌ってみた|covered\s+by|(?<![A-Za-z])cover(?![A-Za-z])', re.I)
_BGM_LIKE_TITLE_RE = re.compile(r'(?<![A-Za-z])bgm(?![A-Za-z])|boss\s*战|boss战|战斗音乐|配乐|背景音乐|游戏音乐|原声带|(?<![A-Za-z])ost(?![A-Za-z])|电台|纯音乐', re.I)
_SONGID_INST_RE = re.compile(r'instrumental|纯音乐|无人声|无唱词|伴奏|off\s*vocal|(?<![A-Za-z])inst\.?(?![A-Za-z])|カラオケ|インスト|karaoke|演奏版|纯曲', re.I)
_SONGID_INFO_CACHE = {}
_SONGID_INFO_LOCK = threading.Lock()

# 鬼畜/电音/meme 判定（W15-A）：只收敛到明确 meme 人物/作品/标签，避免误伤普通 Remix/DJ/Touhou 原曲
_MEME_TITLE_RE = re.compile(
    r'电棍|電棍|(?<![A-Za-z])otto(?![A-Za-z])|(?<![A-Za-z])ybb(?![A-Za-z])|DJGun|轮椅主播|哈比之下|大金妮|大狗叫|大狗到底叫不叫|'
    r'鬼畜调音|鬼畜版|鬼畜翻唱|鬼畜音乐|鬼畜歌曲|鬼畜视频|鬼畜妹?调|音MAD|音mad|YTPMV|原曲不使用|调音狮|'
    r'鬼畜(?!妹)', re.I)
_MEME_TAG_RE = re.compile(r'^(?:鬼畜|鬼畜调音|音MAD|音mad|电棍|大金妮|大狗叫|原曲不使用)$', re.I)


def _songid_info(item):
    """读取本视频听歌识曲缓存（.songid.json）里的曲目信息；未匹配返回 None。"""
    if not isinstance(item, dict):
        return None
    key = str(item.get('key') or item.get('bvid') or '').strip()
    if not key:
        return None
    cands = [key]
    base = key.split('#')[0]
    if base and base != key:
        cands.append(base)
    for kk in cands:
        p = os.path.join(LYRIC_DIR, _safe_key(kk) + '.songid.json')
        try:
            mt = os.path.getmtime(p)
        except Exception:
            continue
        with _SONGID_INFO_LOCK:
            hit = _SONGID_INFO_CACHE.get(p)
            if hit and abs(hit[0] - mt) < 1e-6:
                d = hit[1]
            else:
                try:
                    with open(p, 'r', encoding='utf-8') as f:
                        d = json.load(f)
                except Exception:
                    d = None
                if isinstance(d, dict):
                    _SONGID_INFO_CACHE[p] = (mt, d)
        if isinstance(d, dict) and d.get('ok') and d.get('matched') and (d.get('title') or d.get('artist')):
            return {
                'title': str(d.get('title') or '').strip(),
                'artist': str(d.get('artist') or '').strip(),
                'album': str(d.get('album') or '').strip(),
                'release': str(d.get('release') or '').strip(),
                'cover': str(d.get('cover') or '').strip(),
                'title_cn': str(d.get('title_cn') or '').strip(),
                'origin_text': str(d.get('origin_text') or '').strip(),
                'isrc': str(d.get('isrc') or '').strip(),
                'genre': str(d.get('genre') or '').strip(),
                'source': 'shazam',
                'instrumental': bool(_SONGID_INST_RE.search(str(d.get('title') or '') + ' ' + str(d.get('title_cn') or ''))),
            }
    return None


def _vocal_video_title(item):
    if not isinstance(item, dict):
        return False
    t = str(item.get('title') or '') + ' ' + str(item.get('part') or '')
    tname = str(item.get('tname') or '')
    return bool(_VOCAL_TITLE_RE.search(t) or _VOCAL_TNAME_RE.search(tname))


def _songid_conflict_info(item, cur=None):
    """识曲匹配到 Instrumental/伴奏版、但视频标题是翻唱/中文版等人声版本 → 返回识曲信息（歌词不可套用）。

    若本机 ASR 已实证检出持续人声（如真·人声翻唱被 Shazam 误配到纯音乐版本），不判冲突，避免误伤真实歌词。
    """
    info = _songid_info(item)
    if not (info and info.get('instrumental') and _vocal_video_title(item)):
        return None
    if isinstance(cur, dict) and cur and not (cur.get('song_id_applied') or cur.get('song_id_info') or cur.get('instrumental_conflict')):
        return None
    try:
        _av, _why = _asr_cached_vocal_evidence(item)
        if _av is False:
            return None
    except Exception:
        pass
    return info


def _song_info_public(item):
    info = _songid_info(item)
    if not info:
        return {}
    out = {k: info.get(k) for k in ('title', 'artist', 'album', 'release', 'cover', 'title_cn', 'origin_text', 'genre', 'source') if info.get(k)}
    out['instrumental'] = bool(info.get('instrumental'))
    return out


def _is_stock_asr_line(txt):
    raw = str(txt or '').strip()
    if not raw:
        return True
    try:
        if _MUSIC_ONLY_RE.match(raw):
            return True
    except Exception:
        pass
    p = re.sub(r'[\s\W_]+', '', raw.lower())
    if not p:
        return True
    if p.startswith(('优优独播剧场', 'thankyou', 'thanks', '谢谢', '请不吝', '请订阅', '订阅', '字幕', 'subtitle', 'субтитры',
                     'продолжениеследует', 'applause', '本字幕', '请欣赏', '纯音乐',
                     # W90：Whisper 长静音/纯器乐里的幻听模板（B站搬运/英配源常见）
                     'transcriptionby', 'castingwords', 'amaraorg', 'wererightback', 'wellberightback',
                     'pleasesubscribe', 'subtitlesby', 'transcribedby', 'thankyouforwatching')):
        return True
    if p in ('theend', 'end', 'outromusic', 'music', 'bgm', 'динамичнаямузыка', 'аплодисменты', 'zitherharp',
             'музыка', 'спокойнаямузыка', 'тихаямузыка', 'громкаямузыка', 'фоноваямузыка', 'тишина', 'yooyotelevisionseriesexclusive',
             'поютнаиностранномязыке', 'исполняетсяпесня', 'песнянаиностранномязыке'):
        return True
    if re.fullmatch(r'(?:oh|ah|la|na|da|wo|o|ha|en|nu)+', p):
        return True
    # Whisper 纯音乐常见幻听「I'm sorry. / I'm sorry, I'm sorry.」整句精确匹配（不影响含 sorry 的正常长句）
    if re.fullmatch(r"(?i)\s*(?:i['’]m|i\s+am)\s+sorry[\s.,!…~～]*(?:(?:i['’]m|i\s+am)\s+sorry[\s.,!…~～]*)*", raw):
        return True
    return False


def _asr_sig_compatible(d_sig, ref_sig=None, allow_missing=False, d=None):
    """兼容新旧两种本地 ASR 签名格式（mt1|k=v 与 eff_id:...|cuda:1|dir:...）。

    只在「同一模型目录 或 同一 model_id」且「同一 CUDA/CPU 设备」时视为同模型缓存；
    缺少 model_sig 的旧 linewise 缓存仅在 allow_missing=True 且带 gmv_asr_v/lw_v 标记时放行。
    """
    cur = str(ref_sig if ref_sig is not None else _asr_model_sig() or '')
    old = str(d_sig or '')
    if old and old == cur:
        return True
    if not old:
        return bool(allow_missing and isinstance(d, dict) and (d.get('gmv_asr_v') or d.get('lw_v')))
    def _parse(sg):
        kv = {}
        if sg.startswith('mt1|'):
            for part in sg.split('|')[1:]:
                if '=' in part:
                    k, v = part.split('=', 1)
                    kv[k.strip()] = v.strip()
            ddir = os.path.normcase(os.path.abspath(kv['dir'])) if kv.get('dir') else ''
            dev = 1 if str(kv.get('dev') or '').lower() == 'cuda' else 0
            return (str(kv.get('m') or ''), ddir, dev)
        if sg.startswith('eff_id:'):
            for part in sg.split('|'):
                if part.startswith('eff_id:'):
                    kv['m'] = part[7:]
                elif part.startswith('dir:'):
                    kv['dir'] = part[4:]
                elif part.startswith('cuda:'):
                    kv['cuda'] = part[5:]
            ddir = os.path.normcase(os.path.abspath(kv['dir'])) if kv.get('dir') else ''
            dev = 1 if str(kv.get('cuda') or '') == '1' else 0
            return (str(kv.get('m') or ''), ddir, dev)
        return ('', '', -1)
    a = _parse(old)
    b = _parse(cur)
    # W111：显存/算力预算波动会让已有高质量 ASR 缓存因「模型档位或设备变了」被拒用并重跑（甚至超时拒答）。
    # 按质量单调原则放行：仅当缓存模型档位 >= 当前计划档位（如已缓存 turbo 现计划 small，或同档 GPU 缓存用于 CPU/beam 不同计划）时复用；
    # 反向（small 缓存用于 turbo 计划）仍拒绝。语言请求与时长覆盖检查由调用方照常执行。
    try:
        def _rank_of(m_id, m_dir):
            for s in (str(m_id or '').lower(), str(m_dir or '').lower()):
                if not s:
                    continue
                if 'turbo' in s or 'large-v3' in s or 'large_v3' in s:
                    return 3
                if 'medium' in s:
                    return 2
                if 'small' in s:
                    return 1
            return None
        ra = _rank_of(a[0], a[1])
        rb = _rank_of(b[0], b[1])
        if ra is not None and rb is not None and ra >= rb:
            return True
    except Exception:
        pass
    if a[2] >= 0 and b[2] >= 0 and a[2] != b[2]:
        return False
    if a[1] and b[1]:
        return a[1] == b[1]
    if a[0] and b[0]:
        return a[0].lower() == b[0].lower() or os.path.basename(b[1]).lower().find(a[0].lower()) >= 0
    return False


def _asr_cached_lines(item):
    """读取本视频已缓存的 ASR 行（只读，不触发识别）；返回 (lines, source_tag) 或 ([], '')。"""
    if not isinstance(item, dict):
        return [], ''
    key = str(item.get('key') or item.get('bvid') or '').strip()
    if not key:
        return [], ''
    base = key.split('#')[0]
    for kk in (key, base):
        sk = _safe_key(kk)
        for suf, tag in (('.linewise_asr.json', 'linewise_asr'), ('.local_asr.json', 'local_asr'),
                         ('.sep_asr.json', 'sep_asr'),
                         ('.anchor_asr.json', 'anchor_asr'), ('.asr.json', 'asr'), ('.bcut.json', 'bcut')):
            p = os.path.join(LYRIC_DIR, sk + suf)
            if not os.path.isfile(p):
                continue
            try:
                with open(p, 'r', encoding='utf-8') as f:
                    d = json.load(f)
            except Exception:
                continue
            if suf in ('.linewise_asr.json', '.local_asr.json', '.sep_asr.json', '.anchor_asr.json'):
                try:
                    if not _asr_sig_compatible(d.get('model_sig'), allow_missing=(suf == '.linewise_asr.json'), d=d):
                        continue
                except Exception:
                    pass
            ls = d.get('lines') or []
            if ls:
                return ls, tag
    return [], ''


def _asr_cached_vocal_evidence(item):
    """依据缓存的 ASR 判断是否有持续歌唱人声：返回 (True=无有效人声/False=有持续人声/None=无 ASR 缓存, 说明)。

    只把「非幻觉/非纯音乐占位」的 ASR 行计入人声证据；Whisper 在纯音乐上的 Thank you / Oh oh / 字幕行等不算。
    """
    lines, tag = _asr_cached_lines(item)
    if not lines:
        return None, '无可用 ASR 缓存'
    dur = 0.0
    try:
        dur = float(_it_dur(item) or 0)
    except Exception:
        dur = 0.0
    rows = []
    for x in lines:
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        try:
            t = float(x[0])
        except Exception:
            continue
        txt = str(x[1] or '').strip()
        if _is_stock_asr_line(txt):
            continue
        p = re.sub(r'[\s\W_]+', '', txt)
        if len(p) < 2:
            continue
        # W55：Whisper 在纯音乐/无人声上的短英文幻听（Go/You/The/Oh/Thank you 等）不算持续人声证据
        pl = p.lower()
        if re.fullmatch(r'[a-z]+', pl):
            if len(pl) <= 4 or pl in ('yeah', 'yeahyeah', 'ohh', 'ahh', 'hmm', 'mmm', 'baby', 'honey',
                                      'comeon', 'thankyou', 'thanks', 'music', 'sorry', 'hello', 'hey',
                                      'lala', 'nanana', 'woo', 'woah', 'ooh', 'uh', 'yoyo'):
                continue
        try:
            end = float(x[2]) if len(x) >= 3 and x[2] is not None else t + 2.0
        except Exception:
            end = t + 2.0
        rows.append((t, txt, end))
    n = len(rows)
    chars = sum(len(re.sub(r'[\s\W_]+', '', r[1])) for r in rows)
    span = (max(r[2] for r in rows) - min(r[0] for r in rows)) if rows else 0.0
    if n <= 3 or chars < 14 or (dur > 90.0 and span < dur * 0.12):
        return True, '缓存 ASR 仅 %d 句/%d 字非幻觉文本（%s），无人声持续证据' % (n, chars, tag)
    return False, '缓存 ASR 检出持续人声（%d 句/%d 字，跨度 %.0fs，%s）' % (n, chars, span, tag)


def _credit_only_lines(lines):
    """判断给定歌词行是否只有制作名单/版权声明（没有任何真实唱词）。返回 (bool, 有效唱词行数)。"""
    eff = 0
    total = 0
    for x in (lines or []):
        if isinstance(x, dict):
            txt = str(x.get('text') or x.get('line') or '').strip()
        elif isinstance(x, (list, tuple)) and len(x) >= 2:
            txt = str(x[1] or '').strip()
        else:
            continue
        if not txt:
            continue
        total += 1
        if _is_credit_line(txt):
            continue
        if re.fullmatch(r'(纯音乐|请欣赏|此歌曲为没有填词的纯音乐[，,]?请欣赏|\[?\s*(音乐|前奏|间奏|尾奏)\s*\]?|♪.*)', txt):
            continue
        p = re.sub(r'[\s\W_]+', '', txt)
        if len(p) < 2:
            continue
        eff += 1
    if total <= 0:
        return False, 0
    return bool(eff == 0 or (eff <= 1 and total >= 6)), eff


def detect_meme_video(item):
    """鬼畜/电音/meme 视频判定（W15-A 纯函数，只读 item 字段）。

    命中电棍/♿/大金妮/大狗叫/鬼畜调音/音MAD/YTPMV/原曲不使用等明确 meme 人物/作品/标签时返回
    {'is_meme': True, 'kind': ..., 'reason': ...}；普通 DJ/Remix/東方鬼畜妹原曲不命中。
    """
    if not isinstance(item, dict):
        return {'is_meme': False, 'kind': '', 'reason': ''}
    title = ' '.join(str(item.get(k) or '') for k in ('title', 'search_title', 'part')).strip()
    upper = str(item.get('upper') or '')
    blob = title + ' ' + upper
    m = _MEME_TITLE_RE.search(blob)
    tags = []
    try:
        raw_tags = item.get('tags_list')
        if raw_tags is None:
            raw_tags = item.get('tags')
        if isinstance(raw_tags, str):
            raw_tags = re.split(r'[,，/|]', raw_tags)
        tags = [str(t or '').strip() for t in (raw_tags or []) if str(t or '').strip()]
    except Exception:
        tags = []
    tag_hit = next((t for t in tags if _MEME_TAG_RE.match(t)), '')
    if not m and not tag_hit:
        # 仅标题/UP主明确命中；不因简介里提到「鬼畜」这种泛词误判普通歌曲
        return {'is_meme': False, 'kind': '', 'reason': ''}
    hit = m.group(0) if m else tag_hit
    if re.search(r'电棍|電棍|(?<![A-Za-z])otto(?![A-Za-z])|DJGun|♿|轮椅主播|哈比之下', blob, re.I):
        kind = '电棍/鬼畜调音'
    elif re.search(r'大金妮|大狗叫|大狗到底叫不叫', blob):
        kind = 'meme/鬼畜'
    elif re.search(r'音MAD|音mad|YTPMV|原曲不使用', blob, re.I):
        kind = '音MAD/鬼畜'
    else:
        kind = '鬼畜/电音/meme'
    return {'is_meme': True, 'kind': kind, 'reason': '标题/UP主/标签命中鬼畜 meme 特征「%s」' % hit}


def _is_karaoke_bgm(item):
    """歌曲伴奏/卡拉OK BGM（有人声歌词的原曲伴奏）：不应误判为纯器乐字幕，而应匹配原曲歌词对轴方便跟唱。
    （W16-L：W15-A 编辑时误删本函数，导致自动取词路径 NameError；按 .bak_before_w15a 原实现恢复）"""
    if not item:
        return False
    title = item.get('title') or ''
    if not re.search(r'卡拉\s*OK|纯伴奏|伴奏带|原曲伴奏|伴奏版|原版伴奏|[-_—\s（(]伴奏|伴奏[-_—\s）)]|off\s*vocal|backing\s*track', title, re.I):
        return False
    if re.search(r'钢琴独奏|弦乐四重奏|轻音乐|白噪音|助眠纯音', title):
        return False
    cleaned = re.sub(r'卡拉\s*OK|纯伴奏|伴奏带|原曲伴奏|伴奏版|原版伴奏|off\s*vocal|instrumental', ' ', title, flags=re.I)
    cleaned = re.sub(r'【[^】]*】|\[[^\]]*\]|（[^）]*）|\([^)]*\)', ' ', cleaned)
    qs = extract_song_candidates(cleaned)
    bad = {'伴奏', '纯伴奏', '卡拉ok', 'bgm', 'instrumental', '音乐', '歌曲', '原版', '无损'}
    return any(len(_norm(q)) >= 2 and q.lower() not in bad and not _GENERIC_TAG_RE.match(q) for q in qs)


def _is_instrumental_like(item):
    """是否纯音乐/无人声曲目（W15-A：标题/标签/UP主分区 + 识曲曲名 + 缓存 ASR 人声证据综合；不单凭 BGM 泛词）。"""
    if not item:
        return False
    t = str(item.get('title') or '') + ' ' + str(item.get('part') or '')
    tname = str(item.get('tname') or '')
    _desc_v = str(item.get('desc') or '')[:400]
    has_vocal_word = (bool(_VOCAL_ACT_TITLE_RE.search(t)) or bool(_VOCAL_TNAME_RE.search(tname))
                      or bool(re.search(r'(?:演唱|翻唱|原唱|cover|vocal)\s*[:：]', _desc_v, re.I)))
    if _INST_TNAME_RE.search(tname) and not has_vocal_word:
        return True
    if _INST_TITLE_RE.search(t) and (re.search(r'无人声|无唱词', t) or not has_vocal_word):
        _bgm_vocal_case = bool(re.search(r'(?i)(?<![A-Za-z])bgm(?![A-Za-z])', t)
                               and re.search(r'翻唱|演唱|开口|神曲|OP|ED', t)
                               and not re.search(r'纯音乐|无人声', t))
        if not _bgm_vocal_case:
            return True
    if has_vocal_word:
        return False
    # 识曲曲名明确标注 Instrumental/纯音乐/伴奏且视频标题不是翻唱/有人声版本
    info = _songid_info(item)
    if info and info.get('instrumental') and not has_vocal_word:
        # 识曲常把翻唱/人声视频误配成「伴奏版」；若缓存 ASR 已实证持续人声（非幻觉），不得仅凭识曲判纯音乐
        try:
            _aev, _ = _asr_cached_vocal_evidence(item)
        except Exception:
            _aev = None
        if _aev is not False:
            return True
    # BGM/游戏/战斗音乐或简介明确纯音乐：必须有缓存 ASR 无持续人声证据才判纯音乐（不能只看标题 BGM 泛词）
    desc = str(item.get('desc') or '')[:300]
    if _BGM_LIKE_TITLE_RE.search(t) or re.search(r'纯音乐|无人声|无唱词|纯伴奏', desc):
        ev, _why = _asr_cached_vocal_evidence(item)
        if ev is True:
            return True
    # 器乐演奏/自动弹奏类标题或简介（如《原神》在原神里弹千本樱、自动弹、钢琴演奏）：无演唱词则按器乐处理
    if re.search(r'自动弹|弹奏|钢琴演奏|乐器演奏|纯演奏|在.{0,10}里弹|弹的|演奏版', t + ' ' + desc):
        ev, _why = _asr_cached_vocal_evidence(item)
        if ev is not False:
            return True
    if (re.search(r'小提琴独奏|钢琴独奏|弦乐四重奏|长笛\+钢琴|长笛演奏|器乐|八音盒版|纯享版', t)
            and re.search(r'钢琴|弦乐|长笛|独奏|四重奏', t + ' ' + ' '.join(item.get('tags_list') or []))):
        return True
    try:
        tags = item.get('tags_list') if item.get('tags_list') is not None else _video_tags(item)
    except Exception:
        tags = []
    tag_blob = ' '.join(tags or [])
    # 标签含「纯音乐」需同时带明确器乐标签才判纯音乐（许多歌曲MV/预告片BGM会被UP主打上纯音乐标签）
    if re.search(r'纯音乐', tag_blob) and re.search(r'钢琴|乐器|演奏|合奏|弦乐|独奏|器乐', tag_blob):
        return True
    if re.search(r'钢琴', tag_blob) and re.search(r'改编版|慢速版|变速版|曲$', t):
        return True
    return False


def _instrumental_evidence(item, cur=None):
    """汇总纯音乐判定证据，返回 (is_inst, evidence_str, note)；供缓存/接口明确说明依据。"""
    ev = []
    t = str((item or {}).get('title') or '') + ' ' + str((item or {}).get('part') or '')
    tname = str((item or {}).get('tname') or '')
    if _INST_TITLE_RE.search(t) or _INST_TNAME_RE.search(tname):
        ev.append('title')
    info = _songid_info(item)
    if info and info.get('instrumental'):
        ev.append('songid')
    asr_ev, asr_why = _asr_cached_vocal_evidence(item)
    if asr_ev is True:
        ev.append('asr_no_vocal')
    if isinstance(cur, dict):
        co, eff = _credit_only_lines(cur.get('lines') or [])
        if co and cur.get('lines'):
            ev.append('credits_only')
        if cur.get('instrumental_evidence'):
            try:
                for x in (cur.get('instrumental_evidence') if isinstance(cur.get('instrumental_evidence'), list) else str(cur.get('instrumental_evidence')).split(',')):
                    x = str(x or '').strip()
                    if x and x not in ev:
                        ev.append(x)
            except Exception:
                pass
    vocal_title = bool(_VOCAL_ACT_TITLE_RE.search(t)) or bool(_VOCAL_TNAME_RE.search(tname))
    credits_flag = bool(isinstance(cur, dict) and cur.get('lines') and _credit_only_lines(cur.get('lines') or [])[0])
    # 音频实证检出持续人声（非幻觉 ASR）时，不得仅凭标题/识曲把真实人声曲目判成纯音乐
    if asr_ev is False and not (info and info.get('instrumental') and not vocal_title) and not credits_flag:
        return False, ','.join(ev), asr_why
    is_inst = bool(_is_instrumental_like(item) or (asr_ev is True and (_BGM_LIKE_TITLE_RE.search(t) or (info and info.get('instrumental')))) or (cur and (cur.get('source') == 'instrumental' or cur.get('instrumental')) and ev) or credits_flag)
    if credits_flag and 'credits_only' not in ev:
        ev.append('credits_only')
    if cur and (cur.get('source') == 'instrumental' or cur.get('instrumental')):
        # 已有纯音乐缓存且带明确证据：保持判定，避免被旧的「标题不符即丢弃纯音乐缓存」逻辑翻回
        if cur.get('instrumental_evidence') and not _VOCAL_TITLE_RE.search(t) and not _VOCAL_TNAME_RE.search(tname):
            is_inst = True
    return bool(is_inst), ','.join(ev), asr_why


def _pure_music_subtitle(item, dur, evidence='', note=''):
    """纯音乐/无人声：不硬配唱词、不生成占位假歌词；返回「纯音乐」提示 + 识曲给出的歌名/专辑/作者。"""
    info = _songid_info(item)
    song_info = _song_info_public(item) if info else {}
    notice = '纯音乐（无唱词）'
    if song_info:
        disp = '纯音乐 · %s%s' % (song_info.get('title') or '', (' - ' + song_info.get('artist')) if song_info.get('artist') else '')
        extra = []
        if song_info.get('album'):
            extra.append('专辑：%s' % song_info.get('album'))
        if song_info.get('release'):
            extra.append('发行：%s' % song_info.get('release'))
        if extra:
            disp += '（' + '，'.join(extra) + '）'
        align_note = '纯音乐曲目，不硬配唱词；识曲信息：' + disp
    else:
        align_note = '纯音乐曲目，不硬配唱词；识曲未匹配到歌名/专辑/作者（可点「听歌识曲」或「歌词源」手动选择）'
    if note:
        align_note = note + '；' + align_note
    return {
        'ok': True, 'source': 'instrumental', 'source_name': '纯音乐（无唱词）',
        'match': notice, 'title': notice, 'display_title': '纯音乐',
        'lines': [], 'phonetics': [], 'has_time': True, 'time_ok': True,
        'instrumental': True, 'is_instrumental': True,
        'instrumental_evidence': evidence or 'title',
        'notice': notice, 'song_info': song_info,
        'align_note': align_note, 'line_count': 0,
    }


_AI_PREFIX_TAG_RE = re.compile(r'^(?:AI|ai)\s*[^-—–\s]{1,8}\s*[-—–]\s*')
_AI_FLAFF_WORDS = {'变速', '倍速', '剪辑', '变速剪辑', '加速', '慢速', '加速版', '慢速版', '翻唱', 'ai翻唱', 'ai翻自', '太好听了'}


def _ai_singer_names(title):
    """从标题提取 AI 声线/歌手名（【AI东雪莲】/【AI邓丽君】/AI-千早爱音/AI真寻激情翻唱）；这些名字不是原唱歌手，不能拿去搜曲。"""
    raw = str(title or '')
    out = []
    pats = [r'[【\[（(]\s*(?:AI|ai)\s*([^】\]）)]{1,14})[】\]）)]',
            r'(?:^|[\s，。,》】\]])(?:AI|ai)\s*[-—–]?\s*([^，。！？\s《【\[（(]{1,12})']
    for pat in pats:
        for m in re.finditer(pat, raw):
            nm = str(m.group(1) or '').strip()
            nm = re.sub(r'(?:激情)?翻唱|翻自|翻调|声线|模型|合成|音乐$', '', nm).strip(' -_|')
            if 1 <= len(nm) <= 10 and nm.lower() not in ('翻唱', '音乐', '歌手', 'voice') and nm not in out:
                out.append(nm)
    return out


def _clean_ai_edit_title(title):
    s = title or ''
    # W15-A：去掉开头的【AI东雪莲】/【AI邓丽君】/【AI宵宫】等 AI 声线标签（标题含 AI 歌手名不代表原唱歌手，保留歌名）
    s = re.sub(r'^\s*[【\[（(]\s*(?:AI|ai)\s*[^】\]）)]{0,14}[】\]）)]\s*', '', s)
    # 去掉「AI-千早爱音」类声线前缀（即使前面有【MYGOxBeyond】等厂牌标签）
    s = re.sub(r'^\s*(?:AI|ai)\s*[-—–]\s*[^\s，。！？《》]{1,10}\s*', ' ', s)
    s = re.sub(r'([\s】\]）)])(?:AI|ai)\s*[-—–]\s*[^\s，。！？《》]{1,10}(?=\s|《|$)', r'\1 ', s)
    # 去掉开头的「AI 周杰伦 - 」类声线前缀（注意保留歌名，不把歌手当人名去搜）
    s = _AI_PREFIX_TAG_RE.sub('', s.strip())
    # 「《为俄罗斯服役》，AI真寻激情翻唱」→ 去掉 AI 声线+翻唱字样
    s = re.sub(r'(?:AI|ai)\s*[^，。！？\s《》]{1,10}\s*(?:激情)?翻唱', ' ', s)
    m0 = re.search(r'当?ai\s*[^唱翻\s]{1,10}(?:唱|翻唱|演绎)([^，。！？]{2,16}?)(?:是什么感觉|太好听了|有多好听)', s, flags=re.I)
    if m0:
        s = m0.group(1).strip()
        return s
    s = re.sub(r'AI\s*翻唱|AI\s*翻自|AI\s*合成|ai\s*cover', ' ', s, flags=re.I)
    s = re.sub(r'\d+(?:\.\d+)?\s*倍速|倍速版|变速剪辑|变速版', ' ', s)
    s = re.sub(r'[（(\[]\s*(?:AI翻唱|AI|变速|加速|DJ版)\s*[)）\]]', ' ', s, flags=re.I)
    return s


def _is_fluff_query(q):
    s = (q or '').strip().lower()
    if not s or s in _AI_FLAFF_WORDS:
        return True
    if re.match(r'^\d+(\.\d+)?\s*倍速$', s) or s.startswith('ai ') and len(s) <= 10:
        return True
    if s == 'ai':
        return True
    # AI 歌手/声线名（AI邓丽君 / ai-千早爱音 / AI东雪莲）不能当歌名或原唱去搜
    if re.match(r'^ai[\s\-_·]*[\u4e00-\u9fff]{1,8}$', s):
        return True
    if s in ('超燃卡点', '卡点', '混剪', '剪辑版'):
        return True
    return False


def _queries_for(item, q=''):
    if q:
        return [q]
    raw_title = _primary_search_title(item)   # 多P分P：当前分P标题优先（剥序号/去合集噪声）
    _ai_names = _ai_singer_names(raw_title)

    def _is_ai_singer_tag(t):
        tn = _norm(t)
        if not tn:
            return False
        for _nm in _ai_names:
            nn = _norm(_nm)
            if nn and (tn == nn or (len(nn) >= 2 and (tn.startswith(nn) or nn in tn) and len(tn) <= len(nn) + 6)):
                return True
        return False

    clean_title = _clean_ai_edit_title(raw_title)
    base_qs = list(extract_song_candidates(clean_title, item.get('upper') or ''))
    if not base_qs:
        base_qs = list(extract_song_candidates(raw_title, item.get('upper') or ''))
    _GENERIC_WORDS = {'合集', '串烧', '翻唱', '歌曲', '音乐', '完整版', '纯享', '纯享版', '纯音乐', '歌词', '字幕', '主题曲', 'op', 'ed', 'mv'}
    base_qs = [x for x in base_qs if not _is_fluff_query(x) and str(x).strip().lower() not in _GENERIC_WORDS]
    # W96：「（雨爱版）」这类「X版」不是歌名本身，去掉版本后缀 X 作为首要查询词（只对非通用版本词生效）
    _VER_BASE_STOP = {'完整', '纯享', '高清', '高燃', '超燃', '燃', '女声', '男声', '女生', '男生', '童声', '戏腔', '翻唱', '现场',
                      '伴奏', '纯音乐', '加长', '精华', '官方', '正式', '原唱', '原版', '修复', '重制', '无损', '合集', '串烧',
                      '联动', '合作', '舞台', '录音室', '卡点', '变速', '慢速', '加速', '升调', '降调', '升key', '降key', '钢琴',
                      '吉他', '哼唱', '混剪', '剪辑', '特效', '中文', '英文', '日语', '粤语', '方言', '摇滚', '电音', '古风', '治愈',
                      '热血', '甜妹', '御姐', '合唱', '对唱', '二创', '鬼畜', '恶搞', '配音', '剧情', '结局', '前奏', '副歌', '高潮',
                      '片段', '解说', '精选', 'live', 'dj', 'remix', 'mix', 'mashup', 'ai', 'mv', 'bgm', 'demo', 'cover'}
    _ver_bases = []
    for _s in base_qs:
        _s = str(_s or '').strip()
        if len(_s) >= 3 and _s.endswith('版'):
            _b = _s[:-1].strip(' -_|·')
            if (len(_norm(_b)) >= 2 and _b.lower() not in _VER_BASE_STOP and _b.lower() not in _GENERIC_WORDS
                    and not _is_fluff_query(_b)):
                _ver_bases.append(_b)
    if _ver_bases:
        base_qs = list(dict.fromkeys(_ver_bases + base_qs))
    extra_clean = []
    for s in base_qs:
        s2 = re.sub(r'(?<![A-Za-z])(?:OP\d?|ED\d?)$', '', s, flags=re.I).strip(' -_|')
        if s2 and len(s2) >= 2 and s2.lower() != s.lower():
            extra_clean.append(s2)
    # 分P标题「… - 明确曲名 (歌手)」横杠后的曲名段作为首要补充；不带横杠的分P（如钢铁洪流 Marching_4）不拆噪声词
    part_qs = []
    try:
        _pt = _part_title_of(item)
        if _pt:
            _segs = [x.strip(' -_|·') for x in re.split(r'\s*[-–—]\s*', _pt) if x.strip(' -_|·')]
            _gen_tail = {'full', '完整版', '纯享', '纯享版', '完整', '纯音乐', '官方', 'mv', '歌词', '伴奏', 'live'}
            def _ok_part_q(x):
                x = re.sub(r'[（(\[].*?[)）\]]', '', x or '').strip(' -_|·')
                x = re.sub(r'^(?:OP|ED)\s*\d*\s*', '', x, flags=re.I).strip(' -_|·')
                return 2 <= len(_norm(x)) <= 40 and x.lower() not in _gen_tail and x.lower() not in _GENERIC_WORDS \
                    and not _is_fluff_query(x)
            _cands = []
            if len(_segs) >= 2:
                _head, _tail = _segs[0], _segs[-1]
                _cands.append((_head + ' ' + _tail).strip())   # 「歌名 歌手」最稳
                _cands.append(_head)                            # 「歌名」优先于歌手
                _cands.append(_tail)
            else:
                _cands.append(_pt)
            for _c in _cands:
                if _ok_part_q(_c):
                    _c2 = re.sub(r'[（(\[].*?[)）\]]', '', _c).strip(' -_|·')
                    if _c2 and _c2 not in part_qs:
                        part_qs.append(_c2)
    except Exception:
        pass
    qs = list(dict.fromkeys(part_qs[:3] + base_qs[:4] + part_qs[3:] + extra_clean))[:8]
    seen = set(x.lower() for x in qs)
    try:
        tags = _video_tags(item)
    except Exception:
        tags = []

    def _bad_tag(t):
        s = (t or '').strip()
        if not s or _GENERIC_TAG_RE.match(s):
            return True
        if _is_ai_singer_tag(s):
            return True
        if re.search(r'挑战赛|大赛|比赛|企划|歌单|playlist|入坑|合集', s, re.I):
            return True
        if len(s) >= 6 and re.search(r'[你我他她这那]|为什么|的', s):
            return True
        # W18-L：删除硬编码卡通名标签黑名单；AI 声线名统一走通用正则（任意 1~6 汉字/明确词），不再枚举具体人名
        if re.match(r'^(?:AI|ai)[\s\-_·]*(?:音乐|翻唱|歌手|歌声)?$', s) or re.match(r'^(?:AI|ai)[\s\-_·]*[\u4e00-\u9fff]{1,6}$', s):
            return True
        if re.fullmatch(r'.{1,5}版', s):
            return True
        if re.fullmatch(r'\d{2,4}年代?', s) or s in ('日本', '中国', '韩国', '复古') or re.search(r'MV$', s, re.I):
            return True
        return False

    tags = [t.strip() for t in tags if t and not _bad_tag(t)]

    def _tag_rank(s):
        if re.search(r'[\u3040-\u30ff]', s):
            return (0, abs(min(len(s), 10) - 4))
        if re.search(r'[A-Za-z]{2,}\s+[A-Za-z]{2,}', s):
            return (1, abs(min(len(s), 18) - 10))
        # W95：单个拉丁词标签常是原曲名/乐队名（如 oblivious / kalafina），应与多词拉丁标签同级前移；
        # 过滤技术/版本/泛词标签，仅收长度>=5、非常见停用词的纯拉丁词。
        if (re.fullmatch(r"[A-Za-z][A-Za-z0-9'\-]{4,}", s)
                and _norm(s) not in _LATIN_TITLE_NAME_STOP
                and not re.fullmatch(r'(?i)(?:anime|jpop|jrock|japanese|english|chinese|vocaloid|utau|mmd|vtuber|vtb|vup|amv|mad|meme|dance|nightcore|acg|piano|guitar|tvsize|official|audio|vocal|original|arrange|hires|tv|live|cover|remix|medley|mashup|version|inst)', s)):
            return (1, abs(min(len(s), 18) - 10))
        if re.search(r'[\u4e00-\u9fff]', s):
            return (2, 0 if 3 <= len(s) <= 8 else 1, abs(len(s) - 4))
        return (3, -len(s))

    tags.sort(key=_tag_rank)
    tag_added_list = []
    added = 0
    _max_tags = 0 if _part_title_of(item) else 4    # 分P有实际曲名：合集级标签不再进查询
    for tg in tags:
        if added >= _max_tags:
            break
        low = tg.lower()
        if low in seen:
            continue
        has_cjk = bool(re.search(r'[\u3040-\u30ff\u4e00-\u9fff]', tg))
        if (has_cjk and 2 <= len(tg) <= 14) or (not has_cjk and 4 <= len(tg) <= 28):
            seen.add(low)
            qs.append(tg)
            tag_added_list.append(tg)
            added += 1
    if qs and tag_added_list:
        q0 = qs[0]
        if re.search(r'[你我他她这那]|啊{2}|为什么|的.*(?:喂|唱)|难度|救命', q0) or len(q0) > 13:
            core_qs = [x for x in qs if x not in tag_added_list]
            qs = list(dict.fromkeys(core_qs[:3] + tag_added_list[:3] + core_qs[3:] + tag_added_list[3:]))[:10]   # 前3标签移到前3核心歌名之后，不抢核心位置也不丢标签词
    if qs and tags and _max_tags > 0:
        top_q = qs[0]
        for tg in tags:
            if (2 <= len(tg) <= 20 and not re.search(r'[A-Za-z]', tg)
                    and re.search(r'[\u4e00-\u9fff]', tg) and tg.lower() not in top_q.lower()):
                combo = (top_q + ' ' + tg).strip()
                if combo.lower() not in seen and len(combo) <= 40:
                    qs.append(combo)
                    seen.add(combo.lower())
                    break
    qs = [x for x in qs if not _is_fluff_query(x)]
    if not qs:
        qs = [_clean_query_text(_clean_ai_edit_title((item.get('title') or '')[:30])) or _clean_ai_edit_title((item.get('title') or '')[:24])]
    return qs[:10]


def _artist_only_tokens(item):
    """仅代表歌手/AI 声线/虚拟歌手/UP 主/企划标签的归一化词（不能当歌名去衡量候选歌名相关性，W16-L）。"""
    toks = set()
    if not isinstance(item, dict):
        return toks
    title = str(item.get('title') or '')
    for nm in _ai_singer_names(title):
        nn = _norm(nm)
        if len(nn) >= 2:
            toks.add(nn)
    up = _norm(item.get('upper') or '')
    if len(up) >= 2:
        toks.add(up)
    for m in re.finditer(r'[【\[（(]([^】\]）)]{1,28})[】\]）)]', title):
        inner = m.group(1).strip()
        rest = (title[:m.start()] + ' ' + title[m.end():]).strip()
        if not inner or len(_norm(rest)) < 2 or re.search(r'[《》]', inner):
            continue
        toks.add(_norm(inner))
        for part in re.split(r'\s*[xX×&/+／]\s*|\s+-\s+', inner):
            pn = _norm(part)
            if len(pn) >= 2:
                toks.add(pn)
    return {t for t in toks if len(t) >= 2}


def _strip_artist_from_query(q, item, toks=None):
    s = str(q or '').strip()
    if not s:
        return ''
    toks = toks if toks is not None else _artist_only_tokens(item)
    if not toks:
        return s
    parts = [p for p in re.split(r'\s+', s) if p]
    kept = []
    for p in parts:
        pn = _norm(p)
        if pn and pn in toks:
            continue
        kept.append(p)
    return ' '.join(kept).strip()


def _core_name_queries(item, cand=None, queries=None):
    """歌名相关性核心查询：剔除 AI 声线/括号歌手标签/UP 主等仅歌手查询（W16-L 防错歌守卫）。

    例：《【星尘infinity】血液型 中文》尾部组合查询「血液型 中文 星尘infinity」→「血液型 中文」；
    标签查询「星尘Infinity」不再参与歌名相似度，避免艺人名嵌入歌名（繁星，黯夜 feat.星尘Infinity）骗分。
    """
    toks = _artist_only_tokens(item)
    raw = []
    for q in ([cand] if cand else []) + list(queries or [])[:3]:
        if q and q not in raw:
            raw.append(q)
    out = []
    for q in raw:
        s = _strip_artist_from_query(q, item, toks)
        if s and _norm(s) and s not in out:
            out.append(s)
    return out or [q for q in raw if q]


def song_name_relevant(name, item, queries=None, cand=None, min_ns=26.0, extra_names=None):
    """候选歌名与曲目标题核心歌名是否相关（0~56 分制），供错歌守卫/ASR 语种误判容错使用。
    extra_names：候选曲库别名/译名（netease alia/tns），如《血液型》↔《Группа крови》。"""
    if queries is None:
        try:
            queries = _queries_for(item, '')
        except Exception:
            queries = []
    best = 0.0
    for nm in [name or ''] + [str(x) for x in (extra_names or []) if x]:
        try:
            ns = _name_score(nm, queries, cand=cand, item=item)
        except Exception:
            ns = 0.0
        if ns > best:
            best = ns
    return bool(best >= min_ns), best


def _name_score(name, queries, cand=None, item=None):
    bname = _song_base_name(name)
    base_nns = [_norm(seg) for seg in [bname] + re.split(r'[/／|]', bname) if _norm(seg)] or [_norm(name)]
    qs_core = _core_name_queries(item, cand=cand, queries=queries) if item is not None else []
    if not qs_core:
        for q in ([cand] if cand else []) + list(queries or [])[:3]:
            if q and q not in qs_core:
                qs_core.append(q)
    best = 0.0
    for qi, q in enumerate(qs_core[:4]):
        qn = _norm(q)
        if not qn:
            continue
        s = max(_sim_ratio(nn, qn) for nn in base_nns) * 56
        if cand and q != cand and qi >= 1:
            s = min(52.0, s)
        if s > best:
            best = s
    if best < 18 and queries:
        for q in list(queries)[4:6]:
            if item is not None and _strip_artist_from_query(q, item) == '':
                continue
            qn = _norm(q)
            if len(qn) >= 3:
                s = max(_sim_ratio(nn, qn) for nn in base_nns) * 28
                best = max(best, min(14.0, s))
    return round(best, 1)


def _dur_score(dur, target):
    if not dur or not target:
        return 0
    d = abs(float(dur) - float(target))
    if d <= 3:
        return 25
    if d <= 8:
        return 12
    if d <= 15:
        return 3
    if d > 28:
        return -25
    return -8


_TITLE_HEAD_TAG_RE = re.compile(r'^.{1,28}(?:（[^）]{1,18}(?:DJ|dj|版|Remix|remix)[^）]*）|\([^)]{1,18}(?:DJ|dj|Ver|ver)[^)]*\))\s*[-–—]\s*.{1,22}$')
_COPYRIGHT_EXTRA_RE = re.compile(r'未经著作权|著作权人许可|不得翻唱|翻录或使用|未经许可.{0,12}(?:翻唱|翻录|使用)|©\s*\d{4}')


def _fill_interior_vocal_gaps_from_cache(out, item, dur):
    """非 subset/非手动固化的新鲜 LRC：若本曲已缓存 ASR 人声显示存在大空档漏词（相邻歌词间隔 >=18s 且内部有密集唱句），
    复用 smart_lyric._fill_uncovered_clusters（budget='eco' 且 max_searches=0 → 纯本地 CPU 插词，零网络搜索、零新 ASR 子进程）
    用本曲缓存 ASR 听写补平「整段缺失的大空档」，不把听写错词混进正常密集覆盖的原词区。"""
    if not isinstance(out, dict) or not out.get('ok') or not out.get('lines') or len(out['lines']) < 6:
        return out
    src = str(out.get('source') or '')
    if src not in ('netease', 'kugou', 'kuwo', 'migu', 'lrclib'):
        return out
    if out.get('subset_extracted') or out.get('manual_aligned') or out.get('confirmed_by_user') or out.get('retime_unanchored'):
        return out
    key = str(out.get('key') or item.get('key') or '')
    dur_v = float(dur or item.get('duration') or 0.0)
    if dur_v <= 0:
        return out
    try:
        lts = sorted(float(x[0]) for x in out['lines'])
        # 只针对显著大于普通间奏呼吸的大空档（>=max(22s, 总长*7%)）考虑补全，避免 18~20s 正常器乐间奏被误塞空耳词
        min_big_gap = max(22.0, dur_v * 0.07)
        big_gaps = [(lts[i - 1], lts[i]) for i in range(1, len(lts)) if (lts[i] - lts[i - 1]) >= min_big_gap]
        if not big_gaps:
            return out
        asr_lines, lang_s, ch_s = [], '', []
        # 优先逐句 ASR 缓存（.linewise_asr.json），再退 smart 缓存（只读缓存，绝不触发识别）
        try:
            with open(_lw_asr_cache_path(key), 'r', encoding='utf-8') as _f:
                sd = json.load(_f) or {}
            for x in (sd.get('lines') or []):
                if isinstance(x, (list, tuple)) and len(x) >= 2:
                    asr_lines.append([float(x[0]), str(x[1]), float(x[2]) if len(x) >= 3 and x[2] else float(x[0]) + 2.5])
            lang_s = str(sd.get('lang') or sd.get('asr_lang') or '')
        except Exception:
            pass
        if len(asr_lines) < 4:
            try:
                import smart_lyric as _sl_f
                cd = _sl_f.read_cached_asr(key) or {}
                tmp_ls = []
                for x in (cd.get('lines') or []):
                    if isinstance(x, (list, tuple)) and len(x) >= 2:
                        tmp_ls.append([float(x[0]), str(x[1]), float(x[2]) if len(x) >= 3 and x[2] else float(x[0]) + 2.5])
                if len(tmp_ls) >= 4:
                    asr_lines, lang_s = tmp_ls, str(cd.get('lang') or lang_s or '')
                    ch_s = cd.get('chars') or []
            except Exception:
                pass
        if len(asr_lines) < 4:
            return out
        asr_clean = _clean_credit_lines([x for x in asr_lines if not _is_stock_asr_line(x[1]) and len(_norm(x[1])) >= 2])
        asr_clean = [x for x in asr_clean if not _COPYRIGHT_EXTRA_RE.search(str(x[1])) and not re.search(r'^[作曲词编混]|\S+\s+\S{2,4}$', '')]
        if len(asr_clean) < 4:
            return out
        # 大空档内部必须确实有 >=3 句人声唱行（>=2 种不同文本），排除器乐段单句幻听
        real_big_gap = False
        for ga, gb in big_gaps:
            in_g = [x for x in asr_clean if ga + 2.0 < x[0] < gb - 2.0]
            if len(in_g) >= 3 and len(set(_norm(x[1]) for x in in_g)) >= 2:
                real_big_gap = True
                break
        if not real_big_gap:
            return out
        import smart_lyric as _sl_fill
        merged, finfo = _sl_fill._fill_uncovered_clusters(
            item, out['lines'], asr_clean, {'lang': lang_s, 'chars': ch_s},
            budget='eco', manual_fast=False, max_searches=0, base_match=str(out.get('match') or ''))
        merged = _clean_credit_lines(merged, item=item)
        added = int((finfo or {}).get('asr_added') or 0) + int((finfo or {}).get('lrc_added') or 0)
        if added <= 0 or not merged or len(merged) <= len(out['lines']):
            return out
        ok_v, _ = _validate_lines(merged, dur_v, True, min_ratio=regular_cover_min_ratio(item, dur_v))
        ov_b, _ = lyric_overrun_bad(merged, dur_v)
        if ok_v and not ov_b:
            out = dict(out)
            out['lines'] = merged
            out['coverage_restored'] = int(out.get('coverage_restored') or 0) + added
            out['align_note'] = ((out.get('align_note') or '') + '；缓存人声检测到大段空档漏词，已用本曲缓存人声补全 %d 句（未联网反查、未改原词主轴）' % added).strip('；')
            try:
                _ensure_phonetics_synced(out)
            except Exception:
                out['phonetics'] = [''] * len(out['lines'])
            return out
    except Exception as _e_fg:
        try:
            app.log('fill interior vocal gaps err:', repr(_e_fg)[:80])
        except Exception:
            pass
    return out


def _clean_credit_lines(lines, item=None):
    """剔除制作名单/版权声明/演职员行/纯音符符号行/LRC 开头「歌名-歌手」标题头，防止混进唱词。
    防误删唱词铁律：标题头只在「首行(idx==0) 且 t<=3.5s 且全曲只出现这一次」时才可能剔除——
    像「Группа крови - на рукаве」这种在副歌中多次出现的真唱词绝不当元信息删掉。"""
    raw_list = [x for x in (lines or []) if isinstance(x, (list, tuple)) and len(x) >= 2]
    text_counts = {}
    for x in raw_list:
        k = re.sub(r'[\W_]+', '', str(x[1] or '').lower())
        text_counts[k] = text_counts.get(k, 0) + 1
    out = []
    for idx, x in enumerate(raw_list):
        txt = str(x[1] or '').strip()
        if not txt:
            continue
        # 纯符号/音符占位（♪、♫ 等无文字内容）；含拉丁扩展字符（西/葡语 é/ó/ñ/ã 等单字感叹句不可误删）
        if not re.search(r'[A-Za-z\u00c0-\u024f\u4e00-\u9fff\u0400-\u04ff\u3040-\u30ff\uac00-\ud7af]', txt):
            continue
        try:
            if _is_credit_line(txt):
                continue
        except Exception:
            pass
        if _BRACKET_META_LINE_RE.match(txt):
            continue
        if re.match(r'^[（(【\[]?\s*(?:版权所有|未经许可|未经授权|请勿使用|all rights reserved|本歌曲|本歌词)', txt, re.I):
            continue
        if _COPYRIGHT_EXTRA_RE.search(txt):
            continue
        # 歌名（xx版）-歌手 头行同样只在首两行且全曲唯一时剔除
        if _TITLE_HEAD_TAG_RE.search(txt) and idx <= 1 and text_counts.get(re.sub(r'[\W_]+', '', txt.lower()), 1) == 1:
            continue
        # 「歌名 - 歌手」无括号标记：仅首行、时间靠前、全曲唯一、且右侧不带逗号等唱词语气标点时剔除
        if idx == 0 and item is not None:
            try:
                t0 = float(x[0])
                nk = re.sub(r'[\W_]+', '', txt.lower())
                if t0 <= 3.5 and text_counts.get(nk, 1) == 1 and _lw_is_title_header(txt, item) and not re.search(r'[，,。.!?！？]', txt):
                    continue
            except Exception:
                pass
        out.append(x)
    return out


_PURE_NOTE_LINE_RE = re.compile(r'[\s♪♫♬♩~〜]+')


def _line_text_of(x):
    if isinstance(x, dict):
        v = x.get('text')
        return '' if v is None else str(v)
    if isinstance(x, (list, tuple)) and len(x) >= 2:
        return '' if x[1] is None else str(x[1])
    return ''


def _line_time_of(x):
    try:
        if isinstance(x, dict):
            return float(x.get('t') or 0.0)
        if isinstance(x, (list, tuple)) and x:
            return float(x[0] or 0.0)
    except Exception:
        pass
    return 0.0


def _copy_lyric_val(v):
    if isinstance(v, list):
        return list(v)
    if isinstance(v, tuple):
        return list(v)
    if isinstance(v, dict):
        return dict(v)
    return v


def _non_sing_keep_indices(lines, item=None):
    """返回 (keep, drop_idx) 原始下标数组：与 _clean_credit_lines 同一套判定 + 纯音符符号行。
    包装为 [t, text, orig_idx] 传入 _clean_credit_lines（原对象 append 返回），保证原下标精确对应。"""
    src = lines if isinstance(lines, list) else []
    n = len(src)
    if not n:
        return [], []
    wrapped = [[_line_time_of(x), _line_text_of(x), i] for i, x in enumerate(src)]
    try:
        cleaned = _clean_credit_lines(wrapped, item=item)
        keep_set = set(x[2] for x in cleaned
                       if isinstance(x, (list, tuple)) and len(x) >= 3 and isinstance(x[2], int))
    except Exception:
        keep_set = set(range(n))
    keep = []
    for i in range(n):
        if i not in keep_set:
            continue
        txt = _line_text_of(src[i]).strip()
        if txt and _PURE_NOTE_LINE_RE.fullmatch(txt):
            continue
        keep.append(i)
    keep_set2 = set(keep)
    drop_idx = [i for i in range(n) if i not in keep_set2]
    return keep, drop_idx


def _prov_bilibili(item, queries):
    sub = _fetch_bili_subtitle(item, 'orig')
    if not sub or len(sub['lines']) < 4:
        return None
    texts = [x[1] for x in sub['lines']]
    if sum(len(t) for t in texts) < 16:
        return None
    return {
        'ok': True, 'source': 'bilibili', 'source_name': 'B站字幕',
        'match': ('平台AI原声识别' if sub.get('ai_type') == 0 and sub.get('is_ai', True) else ('CC字幕 · ' + (sub.get('lan_doc') or sub.get('lan') or ''))),
        'lines': sub['lines'], 'has_time': True,
        'loose_sub': bool(sub.get('loose')), 'is_platform_sub': True,
        'ai_sub': bool(sub.get('is_ai')),
        'sub_lan': sub.get('lan') or '',
    }


def _bitran_real_lines(lines):
    """W41：剔除机翻轨里的占位行（Música / Music / 音乐 / ♪ / 省略号 等）后的有效行。"""
    out = []
    for x in (lines or []):
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        t = str(x[1] or '').strip()
        if not t:
            continue
        if re.fullmatch(r'(?i)(?:m[úu]sica|music|音乐|歌曲|伴奏|instrumental|inst\.?|♪+|♫+|…+|\.{2,}|-+)', t):
            continue
        out.append(x)
    return out


def _prov_bitran(item, queries):
    sub = _fetch_bili_subtitle(item, 'translate')
    if not sub:
        return None
    # W36：翻译轨只接受中/英/日目标语（ai-zh/ai-en/ai-ja / zh-* / en-* 等），并要求足够文本量；
    # 只有 7 行且正文极少（如 Español 的 “Música”）的机翻碎轨不得当歌词，更不能压过本机 ASR。
    # W41：行数/字数改为「剔除占位行后」统计；lan 为空时用 lan_doc 兜底判语种，杜绝西语/葡语等机翻轨蒙混过关。
    real_lines = _bitran_real_lines(sub.get('lines'))
    if len(real_lines) < 8:
        return None
    lan = str(sub.get('lan') or '').strip().lower()
    lan_doc = str(sub.get('lan_doc') or '').strip().lower()
    if lan and not re.match(r'^(?:ai-)?(?:zh|en|ja)', lan):
        return None
    if not lan and lan_doc and not re.match(r'^(?:中文|简体|繁體|繁体|英文|英语|english|chinese|japanese|日语|日文)', lan_doc):
        return None
    tot_chars = sum(len(str(x[1] or '').strip()) for x in real_lines)
    if tot_chars < 60:
        return None
    # W56：B站 AI 翻译轨兜底元数据（来源/置信/优先级/机器翻译/w56-lyr-1；不参与『健康原词』缓存，也绝不覆盖更高优先级原词）
    _w56_lan = str(sub.get('lan') or '').strip().lower()
    _w56_is_zh = ((not _w56_lan) or bool(re.match(r'^(?:ai-)?zh', _w56_lan))
                  or any((k in lan_doc) for k in ('中文', '简体', '繁體', '繁体', 'chinese')))
    _w56_conf = (0.58 if _w56_is_zh else 0.32) if (len(real_lines) >= 8 and tot_chars >= 60) else 0.30
    return {
        'ok': True, 'source': 'bitran', 'source_name': 'B站 AI 翻译',
        'match': '平台AI翻译 · ' + (sub.get('lan_doc') or sub.get('lan') or '') + '（机器翻译）',
        'lines': real_lines, 'has_time': True, 'is_translate': True,
        'translate_fallback': True, 'machine_translated': True,
        'source_priority': 'fallback_translation', 'source_priority_rank': 25,
        'source_confidence': _w56_conf,
        'confidence': ('medium' if _w56_conf >= 0.55 else 'low'),
        'cache_ver': 'w56-lyr-1', 'w56_cache_ver': 'w56-lyr-1',
        'provenance': {'ver': 'w56-lyr-1', 'kind': ('bitran_zh_fallback' if _w56_is_zh else 'bitran_foreign_fallback'),
                       'source': 'bitran', 'model_id': 'bitran', 'quant': 'translate',
                       'machine_translated': True, 'is_original': False,
                       'note': 'B站平台 AI 翻译轨（机器翻译，非原唱原词）'},
        'bitran_meta': {'kind': ('zh_fallback' if _w56_is_zh else 'foreign_fallback'),
                        'translate_lang': (_w56_lan or 'zh'), 'line_count': len(real_lines),
                        'chars': tot_chars, 'lan': sub.get('lan') or '', 'lan_doc': sub.get('lan_doc') or '',
                        'usable_fallback': True, 'confidence': _w56_conf,
                        'reason': 'B站平台 AI 翻译轨（机器翻译译文兜底，非原唱原词）'},
        'bitran_fallback_cached_at': round(time.time(), 3),
        'align_note': 'B站平台 AI 翻译轨兜底（机器翻译译文，非原唱原词）；可手动换源/点「按词重打轴」',
    }


def _prov_netease(item, queries, want_alts=False):
    return _match_netease(item, queries, align=True, want_alts=want_alts)


_LRCLIB_RATE_LOCK = threading.Lock()
_LRCLIB_LAST_TS = [0.0]


def _lrclib_rate_wait():
    with _LRCLIB_RATE_LOCK:
        now = time.time()
        wait = 0.55 - (now - _LRCLIB_LAST_TS[0])
        if wait > 0:
            time.sleep(wait)
        _LRCLIB_LAST_TS[0] = time.time()


# ---- LRCLIB 精确签名查询 /api/get 优先（track_name/artist_name/duration±2s）；默认开启，BM_LRCLIB_GET=0 可回退 ----
_LRCLIB_GET_TIMEOUT = 8.0
_LRCLIB_SEARCH_BUDGET = 36.0  # 与原 3 次 search × 12s 等效的总预算（get 失败不额外拖慢）


def _lrclib_get_enabled():
    try:
        return str(os.environ.get('BM_LRCLIB_GET', '1')).strip().lower() not in ('0', 'false', 'off', 'no')
    except Exception:
        return True


def _lrclib_get_params(item, queries, dur):
    """构造 /api/get 精确签名；dur 未知/不合理或缺少歌名/歌手时返回 None（直接走原 search）。"""
    try:
        if not dur:
            return None
        dur = float(dur)
        if not (5.0 <= dur <= 3600.0):
            return None
        tn = ''
        for q in (list(queries or []) + [item.get('title') or '', item.get('short_name') or '']):
            s = str(q or '').strip()
            if s:
                tn = s
                break
        an = str(item.get('upper') or item.get('artist') or '').strip()
        if not tn or not an:
            return None
        return {'track_name': tn[:80], 'artist_name': an[:60], 'duration': str(int(round(dur)))}
    except Exception:
        return None


def _lrclib_pool_add(pool, c, item, queries, q, dur):
    """把一个 LRCLIB 记录并入候选池（评分口径与原 search 循环一致）；返回该记录得分。"""
    try:
        if not isinstance(c, dict) or c.get('instrumental'):
            return 0.0
        name = c.get('trackName') or ''
        artist = c.get('artistName') or ''
        try:
            cd = float(c.get('duration') or 0)
        except Exception:
            cd = 0
        ns_val = _name_score(name, queries[:6], cand=q)
        sc = ns_val + _dur_score(cd, dur)
        au = _norm(artist)
        itext = _norm((item.get('title') or '') + (item.get('upper') or ''))
        if au and (au in itext):
            sc += 18
        elif au and len(au) >= 4 and au[:4] in itext:
            sc += 12
        cid = str(c.get('id') or (name + artist + str(cd)))
        c['name_ns'] = ns_val
        if cid not in pool or sc > pool[cid][0]:
            pool[cid] = (sc, c, q)
        return float(sc)
    except Exception:
        return 0.0


# W48：/api/get 负缓存（同 歌名|歌手|时长 失败后 30 分钟内不再重复请求，避免 404 刷屏与无谓网络）
_LRCLIB_GET_MISS = {}
_LRCLIB_GET_MISS_TTL = 1800.0



# ===== W90 lyric-iter fixes (20261231) =====
_LRC_ANY_TAG_RE = re.compile(r'^\s*\[[a-zA-Z]{1,8}\s*:[^\]]*\]\s*$')
# W90：整行括号内的演出注释（(fade out with echoes) / [end] / (interlude) ...）不是唱词
_LRC_ANNOT_LINE_RE = re.compile(r'^\s*[\(\[]\s*(?:fade\s*out[^\)\]]*|end|fin\.?|outro|instrumental|interlude|music|applause|repeat[^\)]*)\s*[\)\]]\s*$', re.I)


def _plain_fallback_lines(plain, item=None):
    """LRCLIB plainLyrics 兜底解析（W90）：数据源偶尔把带 [mm:ss.xx] 的同步 LRC 塞进 plainLyrics。
    - 正文行含内嵌时间戳 -> 用 parse_lrc 取真实时间（has_time=True），不再按 3s 均匀伪造轴；
    - 否则按 3s 均匀文本轴（has_time=False）；
    - 两种情况都剔除 LRC 元信息标签（[ar:]/[al:]/[by:]/[length:]/[offset:]...）与署名行，避免标签/时间戳直接显示成歌词。
    返回 (lines, has_time_flag)。"""
    raw = str(plain or '')
    try:
        timed = parse_lrc(raw) if _TS_RE.search(raw) else []
    except Exception:
        timed = []
    if len(timed) >= 3:
        ls = _clean_credit_lines(timed, item=item)
        ls = [x for x in ls if not _LRC_ANY_TAG_RE.match(str(x[1] or ''))
              and not _LRC_ANNOT_LINE_RE.match(str(x[1] or ''))]
        if len(ls) >= 3:
            return ls, True
    txt = []
    for x in raw.splitlines():
        s = x.strip()
        if not s or _LRC_ANY_TAG_RE.match(s):
            continue
        s = _TS_RE.sub('', s).strip()
        if not s or _CREDIT_LINE_RE.match(s):
            continue
        txt.append(s)
    ls = [[round(i * 3.0, 2), t] for i, t in enumerate(txt)]
    try:
        ls = _clean_credit_lines(ls, item=item)
    except Exception:
        pass
    return ls, False


def _match_lrclib(item, queries, want_alts=False):
    dur = _it_dur(item)
    pool = {}
    t0 = time.time()
    get_hit = False
    sig = _lrclib_get_params(item, queries, dur) if _lrclib_get_enabled() else None
    # 显式两段查询（如 “WAVE niki”）：先用 LRCLIB 无时长精确 get(track_name/artist_name) 命中，避免同名曲排序干扰
    try:
        _qparts = str((queries or [''])[0] or '').split()
        if 2 <= len(_qparts) <= 4 and len(queries or []) == 1:
            _lrclib_rate_wait()
            _oneq = _http_json_any('https://lrclib.net/api/get?' + urllib.parse.urlencode(
                {'track_name': _qparts[0], 'artist_name': ' '.join(_qparts[1:])}),
                headers={'User-Agent': UA, 'Accept': 'application/json'}, timeout=10.0)
            if isinstance(_oneq, dict) and not _oneq.get('instrumental') and ((_oneq.get('syncedLyrics') or '').strip() or (_oneq.get('plainLyrics') or '').strip()):
                _scq = _lrclib_pool_add(pool, _oneq, item, [queries[0], _qparts[0]], queries[0], dur) + 120.0
                for _k, _v in list(pool.items()):
                    if _v[1] is _oneq or (isinstance(_v[1], dict) and str(_v[1].get('id')) == str(_oneq.get('id'))):
                        pool[_k] = (_scq, _v[1], _v[2]); break
                if _scq >= 32.0:
                    get_hit = True
    except Exception as _eq:
        app.log('lrclib q exact get failed:', repr(_eq)[:80])
    if sig:
        _ck48 = '|'.join([str(sig.get('track_name') or ''), str(sig.get('artist_name') or ''), str(sig.get('duration') or '')])
        _mt48 = _LRCLIB_GET_MISS.get(_ck48)
        if _mt48 and (time.time() - _mt48) < _LRCLIB_GET_MISS_TTL:
            sig = None
        else:
            try:
                _lrclib_rate_wait()
                one = _http_json_any('https://lrclib.net/api/get?' + urllib.parse.urlencode(sig),
                                     headers={'User-Agent': UA, 'Accept': 'application/json'},
                                     timeout=_LRCLIB_GET_TIMEOUT)
                _LRCLIB_GET_MISS.pop(_ck48, None)
                if isinstance(one, dict) and not one.get('instrumental'):
                    sc_one = _lrclib_pool_add(pool, one, item, queries, sig['track_name'], dur)
                    get_hit = (sc_one >= 32.0 and bool((one.get('syncedLyrics') or '').strip()
                                                       or (one.get('plainLyrics') or '').strip()))
            except Exception as e:
                _LRCLIB_GET_MISS[_ck48] = time.time()
                if len(_LRCLIB_GET_MISS) > 400:
                    _LRCLIB_GET_MISS.clear()
                app.log('lrclib get failed:', sig.get('track_name'), repr(e)[:100])
    # 手动/显式查询如 “WAVE niki”：额外按 track_name=首词 + artist_name=其余 精确检索一次，
    # 避免 /api/search?q= 被同名曲（Wave - The Hit Co./Ocean wave 等）挤掉正确版本。
    try:
        if not get_hit:
            for _q in queries[:2]:
                _parts = str(_q or '').split()
                if 2 <= len(_parts) <= 4:
                    _lrclib_rate_wait()
                    _arrx = _http_json_any('https://lrclib.net/api/search?' + urllib.parse.urlencode(
                        {'track_name': _parts[0], 'artist_name': ' '.join(_parts[1:])}),
                        headers={'User-Agent': UA, 'Accept': 'application/json'}, timeout=10.0)
                    if isinstance(_arrx, list):
                        _want_tn = _norm(_parts[0]); _want_an = _norm(' '.join(_parts[1:]))
                        for _c in _arrx[:20]:
                            _scx = _lrclib_pool_add(pool, _c, item, queries, _q, dur)
                            try:
                                if _norm(_c.get('trackName') or '') == _want_tn and _norm(_c.get('artistName') or '') == _want_an:
                                    for _k, _v in list(pool.items()):
                                        if _v[1] is _c or (isinstance(_v[1], dict) and str(_v[1].get('id')) == str(_c.get('id'))):
                                            pool[_k] = (_v[0] + 80.0, _v[1], _v[2]); break
                            except Exception:
                                pass
    except Exception as _ex:
        app.log('lrclib split search failed:', repr(_ex)[:80])
    for q in ([] if get_hit else queries[:3]):
        try:
            remain = _LRCLIB_SEARCH_BUDGET - (time.time() - t0)
            if remain <= 2.0:
                break
            _lrclib_rate_wait()
            arr = _http_json_any('https://lrclib.net/api/search?q=' + urllib.parse.quote(q),
                                 headers={'User-Agent': UA, 'Accept': 'application/json'},
                                 timeout=min(12.0, remain))
        except Exception as e:
            app.log('lrclib search failed:', q, repr(e)[:100])
            continue
        if not isinstance(arr, list):
            continue
        for c in arr[:20]:
            _lrclib_pool_add(pool, c, item, queries, q, dur)
        if max((v[0] for v in pool.values()), default=0) >= 88:
            break
    cands = sorted(pool.values(), key=lambda x: x[0], reverse=True)
    if not cands or cands[0][0] < 32:
        return None

    def _fetch(c):
        sync = c.get('syncedLyrics') or ''
        ls = _clean_credit_lines(parse_lrc(sync)) if sync else []
        c['has_time_flag'] = True
        if len(ls) < 3:
            # W90：plainLyrics 可能夹带同步 LRC（行内 [mm:ss.xx]）与 [ar:] 元信息标签 -> 统一走 _plain_fallback_lines
            ls, c['has_time_flag'] = _plain_fallback_lines(c.get('plainLyrics') or '', item=item)
        return ls

    timed_cands = []
    for sc, c, q in cands:
        if not (c.get('syncedLyrics') or '').strip():
            continue
        mn = (c.get('trackName') or '') + (' - ' + (c.get('artistName') or '') if c.get('artistName') else '')
        timed_cands.append((sc, dict(c, match_name=mn), q))
    if timed_cands:
        res = _pick_best_timed_candidate(
            timed_cands, item, queries, 'lrclib', 'LRCLIB',
            lambda c: _clean_credit_lines(parse_lrc(c.get('syncedLyrics') or '')), min_score=30, top_n=3, want_alts=want_alts)
        if res:
            return res
    # 纯文本兜底
    best = cands[0]
    c = best[1]
    # W90：plainLyrics 兜底同样先尝试按内嵌 LRC 解析，并剔除元信息标签/署名行
    lines, _has_t = _plain_fallback_lines(c.get('plainLyrics') or '', item=item)
    if len(lines) < 3:
        return None
    return {
        'ok': True, 'source': 'lrclib', 'source_name': 'LRCLIB',
        'match': (c.get('trackName') or '') + (' - ' + (c.get('artistName') or '') if c.get('artistName') else ''),
        'lines': lines, 'has_time': bool(_has_t), 'score': round(best[0], 1),
    }


def _match_kugou(item, queries, want_alts=False):
    dur = _it_dur(item)
    pool = {}
    for q in queries[:5]:
        try:
            u = ('http://mobilecdn.kugou.com/api/v3/search/song?keyword=%s&page=1&pagesize=10&format=json'
                 % urllib.parse.quote(q))
            j = _http_json_any(u, headers={'Referer': 'https://www.kugou.com/'}, timeout=8)
            info = ((j.get('data') or {}).get('info')) or []
        except Exception as e:
            app.log('kugou search failed:', q, repr(e)[:100])
            continue
        for c in info:
            fn = str(c.get('filename') or '')
            h = c.get('hash')
            if not h or not fn:
                continue
            parts = re.split(r'\s+-\s+', fn, maxsplit=1)
            title = parts[1] if len(parts) == 2 else fn
            try:
                cd = float(c.get('duration') or 0)
            except Exception:
                cd = 0
            ns_val = _name_score(title, queries[:6], cand=q)
            sc = ns_val + _dur_score(cd, dur)
            if _KUGOU_BAD_RE.search(fn):
                sc -= 45
            elif _KUGOU_MILD_RE.search(fn):
                sc -= 12
            if _OTHER_VER_RE.search(fn) and not _OTHER_VER_OK_RE.search(item.get('title') or ''):
                sc -= 28
            # 酷狗带翻译名（如「雪の華 (雪之花)」）也计入歌名匹配辅助
            key_h = str(h)
            if key_h not in pool or sc > pool[key_h][0]:
                pool[key_h] = (sc, dict(c, match_name=fn, cd=cd, name_ns=ns_val), q)
        if max((v[0] for v in pool.values()), default=0) >= 80:
            break
    cands = sorted(pool.values(), key=lambda x: x[0], reverse=True)
    if not cands or cands[0][0] < 30:
        return None
    top_cands = cands[:3]

    def _fetch_kg(song_obj):
        c = song_obj
        cd = float(c.get('cd') or 0)
        try:
            dms = int(cd * 1000) if cd else 0
            u2 = ('https://krcs.kugou.com/search?ver=1&man=yes&client=mobi&keyword=&duration=%d&hash=%s'
                  % (dms, urllib.parse.quote(str(c.get('hash')))))
            j2 = _http_json_any(u2, timeout=8)
            ccands = [x for x in (j2.get('candidates') or []) if x.get('id') and x.get('accesskey')]
            ccands.sort(key=lambda x: abs(float(x.get('duration') or 0) - (dms or float(x.get('duration') or 0))))
        except Exception:
            ccands = []
        for cc in ccands[:2]:
            try:
                u3 = ('https://krcs.kugou.com/download?ver=1&client=pc&id=%s&accesskey=%s&fmt=lrc&charset=utf8'
                      % (urllib.parse.quote(str(cc['id'])), urllib.parse.quote(str(cc['accesskey']))))
                j3 = _http_json_any(u3, timeout=8)
                b64 = j3.get('content') or ''
                if not b64:
                    continue
                ls = _clean_credit_lines(parse_lrc(base64.b64decode(b64).decode('utf-8', 'replace')))
                if len(ls) >= 3:
                    return ls
            except Exception:
                continue
        return None

    return _pick_best_timed_candidate(
        top_cands, item, queries, 'kugou', '酷狗音乐', _fetch_kg, min_score=28, top_n=3, align=False, want_alts=want_alts)


def _match_migu(item, queries, want_alts=False):
    best = None
    for q in queries[:3]:
        try:
            sw = urllib.parse.quote('{"song":1}')
            u = ('https://app.c.nf.migu.cn/MIGUM2.0/v1.0/content/search_all.do?pageNo=1&pageSize=8&searchSwitch=%s&text=%s'
                 % (sw, urllib.parse.quote(q)))
            j = _http_json_any(u, headers={'Referer': 'https://m.music.migu.cn/'}, timeout=8)
            arr = ((j.get('songResultData') or {}).get('result')) or []
        except Exception as e:
            app.log('migu search failed:', q, repr(e)[:100])
            continue
        for c in arr:
            name = str(c.get('name') or '')
            if not name or not c.get('lyricUrl'):
                continue
            ns_val = _name_score(name, queries, cand=q)
            sc = ns_val
            try:
                mdur = float(c.get('duration') or 0)
                if mdur > 10000:
                    mdur /= 1000.0
                itd = _it_dur(item)
                if mdur and itd:
                    dd = abs(mdur - itd)
                    sc += 8 if dd <= 10 else (3 if dd <= 25 else (-12 if dd > 90 else -4))
            except Exception:
                pass
            artists = ' '.join(str((s or {}).get('name') or '') for s in (c.get('singers') or []))
            au = _norm(artists)
            itext = _norm((item.get('title') or '') + (item.get('upper') or ''))
            if au and (au in itext or itext in au):
                sc += 10
            if best is None or sc > best[0]:
                best = (sc, dict(c, name_ns=ns_val))
        if best and best[0] >= 60:
            break
    if not best or best[0] < 24:
        return None
    c = best[1]
    try:
        txt = _http_bytes(c.get('lyricUrl'), headers={'Referer': 'https://m.music.migu.cn/'},
                          timeout=8).decode('utf-8', 'replace')
    except Exception as e:
        app.log('migu lyric fetch failed:', repr(e)[:100])
        return None
    lines = _clean_credit_lines(parse_lrc(txt))
    # 咪咕部分 LRC 首行是「歌名 - 歌手」头信息，不是歌词正文，剔除
    if lines and len(lines) > 3 and re.match(r'^\S[^\s]{0,22}\s+-\s+\S[^\s]{0,16}$', lines[0][1]):
        lines = lines[1:]
    if len(lines) < 3:
        return None
    artists = ' / '.join(str((s or {}).get('name') or '') for s in (c.get('singers') or []) if s.get('name'))
    return {
        'ok': True, 'source': 'migu', 'source_name': '咪咕音乐',
        'match': (c.get('name') or '') + ((' - ' + artists) if artists else ''),
        'song_name': str(c.get('name') or ''),
        'lines': lines, 'has_time': True, 'score': best[0], 'name_ns': c.get('name_ns'),
    }


def _clean_asr_lines(raw_lines):
    """剔除纯符号/颜文字幻觉行（如「༼ ༽༽༽」「ლლლ」），只保留含真实文字的有效行。"""
    alines = []
    for x in raw_lines or []:
        try:
            tx = str(x[1] or '').strip()
            if not tx or _MUSIC_ONLY_RE.match(tx) or _SPEECH_NOISE_RE.match(tx):
                continue
            letters = len(re.findall(r'[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7afA-Za-z\u0400-\u04ff]', tx))
            nonspace = len(re.sub(r'\s', '', tx))
            if letters < 2 or letters * 2 < nonspace:
                continue
            t0 = round(float(x[0] or 0), 2)
            t1 = round(float(x[2] or 0), 2) if len(x) > 2 else 0
            alines.append([t0, tx, t1])
        except Exception:
            continue
    return alines


def _prov_asr(item, queries):
    key = item.get('key') or item.get('bvid') or ''
    try:
        import asr as asrmod
        ar = asrmod.read_result(key)
    except Exception as e:
        app.log('asr lyric read error:', repr(e)[:100])
        ar = None
    if not ar or not ar.get('ok') or len(ar.get('lines') or []) < 4:
        return None
    alines = _clean_asr_lines(ar.get('lines') or [])
    # 本机识别质量门槛：至少 5 行、30 个真实文字，且非幻觉循环，防止纯音乐/外语摇滚上 Whisper 吐出幻觉词就当选
    if len(alines) < 5 or sum(len(re.findall(r'\w', x[1])) for x in alines) < 30 or _is_degenerate_asr_lines(alines):
        return None
    return {
        'ok': True, 'source': 'asr', 'source_name': '本机识别字幕',
        'match': ar.get('match') or 'faster-whisper', 'lines': alines, 'has_time': True,
    }


def _prov_bcut(item, queries):
    key = item.get('key') or item.get('bvid') or ''
    try:
        import cloud_asr as cmod
        cr = cmod.read_result(key)
    except Exception as e:
        app.log('bcut lyric read error:', repr(e)[:100])
        cr = None
    if not cr or len(cr.get('lines') or []) < 4:
        return None
    alines = []
    for x in cr.get('lines') or []:
        try:
            tx = str(x[1] or '').strip()
            if not tx:
                continue
            t0 = round(float(x[0] or 0), 2)
            t1 = round(float(x[2] or 0), 2) if len(x) > 2 else 0
            alines.append([t0, tx, t1])
        except Exception:
            continue
    if len(alines) < 4:
        return None
    return {
        'ok': True, 'source': 'bcut', 'source_name': 'B站云字幕',
        'match': cr.get('match') or '必剪云端实时识别', 'lines': alines, 'has_time': True,
        'transcribed_dur': cr.get('transcribed_dur') or 0, 'bcut_took': cr.get('took') or 0,
    }


# 优先级：平台原声轨（同源秒回）→ 必剪云字幕（已预生成同源云识别）→ 网络 LRC → 平台 AI 翻译 → 本地识别（后置兜底）
# ----------------------------------------------------------------------------
# 酷我音乐（免登搜索 search.kuwo.cn + 公开歌词 openapi/v1/www/lyric/getlyric）
# ----------------------------------------------------------------------------
_KUWO_DJ_RE = re.compile(r'(DJ版|DJ\s|变速版|倍速|降调版|升调版|片段|铃声|剪辑版)', re.I)


def _kuwo_clean(s):
    s = str(s or '')
    s = re.sub(r'<[^>]+>', '', s)
    s = s.replace('&nbsp;', ' ').replace('&amp;', '&').replace('\\u0026', '&').replace('\\u0027', "'")
    return re.sub(r'\s+', ' ', s).strip()


def _kuwo_search(q, limit=12):
    q = (q or '').strip()
    if not q:
        return []
    url = ('https://search.kuwo.cn/r.s?all=%s&ft=music&itemset=web_2013&client=kt&pn=0&rn=%d&rformat=json&encoding=utf8'
           % (urllib.parse.quote(q), int(limit or 12)))
    try:
        req = urllib.request.Request(url, headers={
            'User-Agent': UA, 'Referer': 'https://www.kuwo.cn/', 'Accept': '*/*'})
        with urllib.request.urlopen(req, timeout=8) as r:
            raw = r.read().decode('utf-8', 'replace').strip()
        d = ast.literal_eval(raw)
    except Exception:
        return []
    out, seen = [], set()
    for it in (d.get('abslist') or []):
        rid = str(it.get('MUSICRID') or '').replace('MUSIC_', '').strip()
        name = _kuwo_clean(it.get('SONGNAME'))
        art = _kuwo_clean(it.get('ARTIST'))
        if not rid or not rid.isdigit() or not name or rid in seen:
            continue
        seen.add(rid)
        try:
            cd = float(it.get('DURATION') or 0)
        except Exception:
            cd = 0.0
        out.append({
            'id': rid, 'name': name, 'cd': cd, 'duration': int(cd),
            'artists': [{'name': art}] if art else [],
            'match_name': name + ((' - ' + art) if art else ''),
        })
    return out


def _kuwo_lrc(rid):
    url = 'https://www.kuwo.cn/openapi/v1/www/lyric/getlyric?musicId=' + str(rid)
    try:
        req = urllib.request.Request(url, headers={
            'User-Agent': UA, 'Referer': 'https://www.kuwo.cn/',
            'Accept': 'application/json, text/plain, */*'})
        with urllib.request.urlopen(req, timeout=8) as r:
            d = json.loads(r.read().decode('utf-8', 'replace'))
    except Exception:
        return []
    lr = ((d.get('data') or {}).get('lrclist')) or []
    lines = []
    for x in lr:
        try:
            t = round(float(x.get('time') or 0), 2)
        except Exception:
            continue
        txt = _kuwo_clean(x.get('lineLyric')).strip()
        if txt:
            lines.append([t, txt])
    lines.sort(key=lambda z: z[0])
    # W38: 酷我坏 LRC 常见「全行同一时间戳」（或几乎无时间变化），不能用于逐句对齐，整首拒绝交给其它源
    if len(lines) >= 4 and len(set(round(float(z[0]), 2) for z in lines)) <= 1:
        return []
    return _clean_credit_lines(lines)


def _kuwo_search_pool(queries, limit=18):
    pool = {}
    for q in queries[:4]:
        try:
            for c in _kuwo_search(q, 10):
                key_id = c['id']
                title = c['name']
                ns_val = _name_score(title, queries[:6], cand=q)
                sc = ns_val + _dur_score(c['cd'], 0)
                if _KUWO_DJ_RE.search(c['name']):
                    sc -= 25
                if key_id not in pool or sc > pool[key_id][0]:
                    pool[key_id] = (sc, c)
        except Exception:
            continue
    arr = [v[1] for v in sorted(pool.values(), key=lambda x: x[0], reverse=True)]
    return arr[:limit]


def _match_kuwo(item, queries, want_alts=False):
    dur = _it_dur(item)
    title_str = str(item.get('title') or '')
    pool, seen = [], set()
    for q in queries[:5]:
        try:
            for s in _kuwo_search(q, 10):
                if s['id'] not in seen:
                    seen.add(s['id'])
                    s['name_ns'] = _name_score(s['name'], queries[:6], cand=q)
                    pool.append(s)
        except Exception:
            continue
    if not pool:
        return None
    scored = []
    want_dj = bool(re.search(r'(DJ|remix|加速|变速|倍速|降调|升调|慢摇)', title_str, re.I))
    for s in pool:
        sc = s['name_ns'] + _dur_score(s['cd'], dur)
        if _KUGOU_BAD_RE.search(s['name']) and '伴奏' not in title_str:
            sc -= 50
        elif _KUGOU_MILD_RE.search(s['name']):
            sc -= 12
        if _OTHER_VER_RE.search(s['name']) and not _OTHER_VER_OK_RE.search(title_str):
            sc -= 25
        if (not want_dj) and _KUWO_DJ_RE.search(s['name']):
            sc -= 30
        if dur and s['cd'] and s['cd'] < max(40.0, dur * 0.55):
            sc -= 25
        try:
            _am = _artist_match_info(s, item, ([q] if False else []) + list(queries or [])[:4])[0]
            sc += min(22.0, max(0.0, _am)) * 0.9
        except Exception:
            pass
        scored.append((sc, s))
    scored.sort(key=lambda x: x[0], reverse=True)
    cands = [(sc, s, '') for sc, s in scored if sc >= 25][:4]
    if not cands:
        return None

    def _fetch_kw(song):
        return _kuwo_lrc(song.get('id'))

    return _pick_best_timed_candidate(cands, item, queries, 'kuwo', '酷我音乐', _fetch_kw,
                                      min_score=26, top_n=4, align=False, want_alts=want_alts)


PROVIDER_ORDER = [
    ('bilibili', 'B站字幕', _prov_bilibili),
    ('bcut', 'B站云字幕', _prov_bcut),
    ('netease', '网易云音乐', _prov_netease),
    ('lrclib', 'LRCLIB', _match_lrclib),
    ('kugou', '酷狗音乐', _match_kugou),
    ('kuwo', '酷我音乐', _match_kuwo),
    ('migu', '咪咕音乐', _match_migu),
    ('bitran', 'B站 AI 翻译', _prov_bitran),
    ('asr', '本机识别字幕', _prov_asr),
]
PROVIDER_MAP = {pid: (name, fn) for pid, name, fn in PROVIDER_ORDER}


def _bcut_ja_skip(item):
    try:
        import cloud_asr as cmod
        return cmod.is_ja_suspect(item)
    except Exception:
        return False


def _eff_dur(res, dur):
    try:
        td = float((res or {}).get('transcribed_dur') or 0)
        if td > 30 and dur and td < dur:
            return td
    except Exception:
        pass
    return dur


# 常规单曲覆盖跨度门槛：末行时间需覆盖整曲合理比例，避免 19 句短版/翻唱片段覆盖完整歌词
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
    """纯函数：常规单曲覆盖跨度门槛校验，返回 (ok, ratio, reason)。

    - 仅约束常规单曲；长合集/超长视频（>420s 或标题带串烧/合集）、纯音乐、剪辑/混剪/通用标题分支保持原逻辑放行。
    - ASR 只覆盖部分音频时按 covered_to 衡量（但不低于半曲兜底，避免识别异常只覆盖极短前缀时放行短版）。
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
    if ratio < COVER_MIN_RATIO - 0.02:
        return False, round(ratio, 3), (
            '歌词末行仅到 %.1fs（有效时长 %.1fs，覆盖率 %.0f%% < %.0f%%），疑似短版/翻唱片段，拒绝采用'
            % (last_t, eff, ratio * 100.0, COVER_MIN_RATIO * 100.0))
    return True, round(ratio, 3), ''


def regular_cover_min_ratio(item, duration):
    """按条目类型返回自动匹配候选应使用的覆盖门槛；特殊分支返回 None 维持原 0.38 逻辑。"""
    try:
        dur = float(duration or 0)
    except Exception:
        dur = 0.0
    if dur <= 60.0:
        return None
    try:
        title = str((item or {}).get('title') or '')
    except Exception:
        title = ''
    if _COVER_SPECIAL_TITLE_RE.search(title):
        return None
    try:
        if _is_instrumental_like(item) and not _is_karaoke_bgm(item):
            return None
    except Exception:
        pass
    if dur > COVER_LONG_DUR:
        # W-COV：长单曲(>420s)不再整体豁免覆盖门槛，按 55% 长曲门槛拦短版（合集/串烧/纯音乐已在上面豁免）
        try:
            import lyric_covfix as _lcf_r
            return float(_lcf_r.LONG_COVER_MIN_RATIO)
        except Exception:
            return 0.55
    return COVER_MIN_RATIO


def lyric_overrun_bad(lines, duration):
    """终态超尾检查（纯函数）：在抽句/逐句对齐之后调用，判断最终歌词是否大量超出本曲片尾。
    不在前置 _validate_lines 拦截过长原 LRC，以免误伤先拿完整原 LRC 再按本曲人声抽句裁切的翻唱跳段场景。
    返回 (bad, reason)。允许末行最多超出总长 15%（且至少 8s 容差），或超片尾 3s 以上的行占比不超过 10%。"""
    try:
        dur = float(duration or 0.0)
    except Exception:
        dur = 0.0
    if not lines or dur <= 30.0:
        return False, ''
    try:
        ts = [float(x[0]) for x in lines if isinstance(x, (list, tuple)) and x]
    except Exception:
        return True, '非法时间戳'
    if not ts:
        return False, ''
    last_t = max(ts)
    after_end = sum(1 for t in ts if t > dur + 3.0) / float(len(ts))
    overrun_allow = max(8.0, dur * 0.15)
    if last_t > dur + overrun_allow or after_end > 0.10:
        return True, '歌词超出本曲结尾过多（末行 %.1fs / 总长 %.1fs，超尾行占比 %.0f%%）' % (last_t, dur, after_end * 100)
    return False, ''


def rescue_timeline_lines(lines, duration, min_ratio=None):
    """时间轴救援（纯函数，只改时间戳，绝不改文本原词与顺序）：

    1) 轻微超尾（末行略超本曲片尾）：裁掉超出 dur + 3s 的尾行（保留比例与覆盖足够时才接受）；
    2) 长版原词配短视频/加速剪辑（超尾 10%~数倍且整体跨度成比例）：按比例整体重映射 t * (target_span / orig_span)；
    返回 (new_lines_or_None, note, flags_dict)。不适用于手动确认歌词（调用方负责过滤，本函数亦检查入参字段不适用列表参数）。
    """
    dur = 0.0
    try:
        dur = float(duration or 0.0)
    except Exception:
        dur = 0.0
    if not lines or len(lines) < 4 or dur <= 30.0:
        return None, '', {}
    clean = []
    for x in lines:
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            return None, '', {}
        try:
            t = float(x[0])
        except Exception:
            return None, '', {}
        clean.append([round(max(0.0, t), 3), x[1]])
    ts = [x[0] for x in clean]
    first_t, last_t = min(ts), max(ts)
    # 1) 轻微超尾先裁尾（末行超 15%~35% 且超尾行占少数）：裁掉超出 dur+3s 的尾行
    inside_cnt = sum(1 for t in ts if t <= dur + 3.0)
    kept_trim = [[x[0], x[1]] for x in clean if x[0] <= dur + 3.0]
    last_kept = max([x[0] for x in kept_trim] or [0.0])
    if (last_t > dur + max(8.0, dur * 0.15)
            and last_t <= dur * 1.40
            and len(kept_trim) >= max(4, int(len(clean) * 0.55))
            and last_kept >= dur * 0.50):
        ok_t, _ = _validate_lines(kept_trim, dur, True, min_ratio=min_ratio)
        ov_b, _ = lyric_overrun_bad(kept_trim, dur)
        if ok_t and not ov_b:
            return kept_trim, ('时间轴救援：裁掉超出本曲片尾 %.0fs 的超尾 %d 行，保留原词正文与时间顺序'
                               % (last_t - dur, len(clean) - len(kept_trim))), {'retimed_trimmed': True}
    # 2) 整体长版配短版/加速版：按原活跃跨度整体比例缩放（t_new = t * (target_span / orig_span)）
    orig_span = max(1.0, last_t)
    target_span = max(10.0, dur - max(2.0, dur * 0.025))
    ratio_scale = target_span / orig_span
    if last_t > dur * 1.10 and 0.20 <= ratio_scale < 0.98 and last_t <= dur * 4.5:
        scaled = [[round(max(0.0, x[0] * ratio_scale), 2), x[1]] for x in clean]
        # 防相邻句缩放后重叠/倒退
        for i in range(1, len(scaled)):
            if scaled[i][0] <= scaled[i - 1][0]:
                scaled[i][0] = round(scaled[i - 1][0] + 0.2, 2)
        ok_s, _ = _validate_lines(scaled, dur, True, min_ratio=min_ratio)
        ov_b2, _ = lyric_overrun_bad(scaled, dur)
        if ok_s and not ov_b2 and scaled[-1][0] <= dur + 3.0:
            return scaled, ('时间轴救援：识别为长版词配短/加速版，整体时间轴按比例 %.3f 重映射（原词未改）' % ratio_scale), {
                'retimed_scaled': True, 'retime_scale': round(ratio_scale, 4),
            }
    return None, '', {}


def _validate_lines(lines, duration, has_time=True, min_ratio=None):
    """时间轴可信度校验：返回 (ok, reason)。纯文本（has_time=False）只显示不滚动。

    min_ratio：常规单曲传入更严格的末行覆盖门槛（如 0.65）；为 None 时保持原 0.38 宽松逻辑（长合集/纯音乐等）。
    duration 传 0（或 <=30）表示「时长不可信/未知」（多P/合集总时长拿不到分P时长），覆盖率判定整体跳过。
    """
    if not lines or len(lines) < 3:
        return False, '有效行数不足（%d 行）' % len(lines or [])
    chars = sum(len(re.sub(r'\W', '', str(x[1] or ''))) for x in lines)
    if chars < 10:
        return False, '有效歌词字数过少'
    if has_time and duration and duration > 30:
        ts = [float(x[0]) for x in lines]
        first_t, last_t = min(ts), max(ts)
        dur_f = float(duration)
        ratio = last_t / dur_f
        inside = sum(1 for t in ts if -2.0 <= t <= dur_f + 2.0) / max(1, len(ts))
        need_ratio = 0.38 if min_ratio is None else float(min_ratio)
        # 覆盖率门槛加 2 个百分点浮点容差，杜绝「末行占比 65.0%，门槛 65%」因浮点尾差被误拒
        strict_bad = (ratio < need_ratio - 0.02) if min_ratio is not None else (ratio < need_ratio - 0.02 and inside < 0.85)
        # W60 误拒修复：全部行都落在本曲时长窗口内(inside=100%)，说明时间轴本身没有越界，
        # 末行占比偏低通常只是分母 duration 偏大（多P/合集总时长被当成本曲时长）→ 不再按末行占比判死。
        # 真错版仍由 行数不足/字数过少/时间戳越界(inside<45%)/大量超尾/首行延迟/行间隔 拦截。
        _inside_full = inside >= 0.999
        if _inside_full and ratio >= 0.38:
            strict_bad = False
        elif _inside_full and dur_f > 420.0 and last_t >= 45.0:
            # 长视频(dur>420s)而歌词只覆盖前 20% 左右：duration 基本不是本曲时长，按「时长不可信」放行
            strict_bad = False
        if inside < 0.45 or strict_bad:
            return False, ('歌词时长覆盖不足（末行占比 %.0f%%，行内比例 %.0f%%，门槛 %.0f%%；'
                           '末行 %.1fs / 判定时长 %.1fs，来源见 align_note），疑似版本长短不匹配'
                           % (ratio * 100, inside * 100, need_ratio * 100, last_t, dur_f))
        if last_t > dur_f * 1.35 and inside < 0.70:
            return False, '大量歌词超出曲目时长（仅 %.0f%% 在内）' % (inside * 100)
        if first_t > min(150.0, dur_f * 0.55):
            return False, '首行延迟超过 %.0f 秒' % min(150.0, dur_f * 0.55)
        avg_gap = (last_t - first_t) / max(1, len(lines) - 1)
        if avg_gap > 26:
            return False, '平均行间隔过大（%.1fs）' % avg_gap
    return True, ''


# W60 日志降噪：多来源（netease/kugou/kuwo/migu/lrclib）对同一首歌会各拒一次，逐个刷屏无法定位
_TIME_REJECT_SEEN = {}
_TIME_REJECT_LOCK = threading.Lock()
_TIME_REJECT_WIN = 300.0


def _log_time_reject(pid, why, item=None):
    """同一 (曲目 key, 原因类型, 末行占比区间, 时长区间) 在 5 分钟窗口内只写一条日志。

    折叠掉的重复条目仍完整进 tried / error 文本，不影响前端与排查信息。
    """
    reason = str(why or '')
    try:
        key = str((item or {}).get('key') or (item or {}).get('bvid') or '')
    except Exception:
        key = ''
    dur, dsrc = 0.0, ''
    try:
        dur, dsrc = _dur_probe(item)
    except Exception:
        pass
    kind = re.sub(r'\d+(?:\.\d+)?', '#', reason)[:48]
    try:
        mb = re.search(r'末行占比 (\d+)%', reason)
        rb = (int(mb.group(1)) // 10) if mb else -1
    except Exception:
        rb = -1
    try:
        db = int(float(dur or 0) // 60.0)
    except Exception:
        db = 0
    sig = (key or '~(nokey)', kind, rb, db)
    now = time.time()
    folded = 0
    with _TIME_REJECT_LOCK:
        hit = _TIME_REJECT_SEEN.get(sig)
        if hit and now - hit[0] < _TIME_REJECT_WIN:
            _TIME_REJECT_SEEN[sig] = (hit[0], hit[1] + 1)
            return
        if hit:
            folded = hit[1]
        _TIME_REJECT_SEEN[sig] = (now, 0)
        if len(_TIME_REJECT_SEEN) > 400:
            try:
                for k in [k for k, v in list(_TIME_REJECT_SEEN.items()) if now - v[0] > 1800.0]:
                    _TIME_REJECT_SEEN.pop(k, None)
            except Exception:
                pass
    app.log('lyrics source %s rejected by time check: %s（判定时长 %.0fs/来源 %s）%s'
            % (pid, reason, float(dur or 0), dsrc or '-',
               ('（同曲同因近 5 分钟已折叠 %d 条）' % folded) if folded else ''))


PHON_VER = 7   # v7: 扩展拉丁/日/韩/俄/希腊/越南/土耳其/波兰等语种注音与通用回退；phonetics 与 lines 严格等长
LYRIC_CACHE_VER = 20   # v17: 分P独立时长/part歌名优先匹配+伴奏BGM原词对轴+手动选词自动对轴写缓存


def _attach_phonetics(res):
    return _ensure_phonetics_synced(res)


def _run_provider_cached(pid, item, queries, align=True):
    key = item.get('key') or item.get('bvid') or ''
    try:
        asr_sig = os.path.getmtime(os.path.join(LYRIC_DIR, _safe_key(key) + '.asr.json'))
    except Exception:
        asr_sig = 0
    try:
        bcut_sig = os.path.getmtime(os.path.join(LYRIC_DIR, _safe_key(key) + '.bcut.json'))
    except Exception:
        bcut_sig = 0
    ck = (key, pid, tuple(queries[:3]), bool(align), asr_sig, bcut_sig)
    now = time.time()
    with _LOCK:
        hit = _PROBE_CACHE.get(ck)
        if hit and now - hit[0] < 120 and hit[1] is not None:
            return dict(hit[1])
    fn = PROVIDER_MAP[pid][1]
    if pid == 'netease':
        res = _match_netease(item, queries, align=align)
    else:
        res = fn(item, queries)
    if res is not None:
        with _LOCK:
            _PROBE_CACHE[ck] = (now, dict(res))
            if len(_PROBE_CACHE) > 300:
                for k, _ in sorted(_PROBE_CACHE.items(), key=lambda kv: kv[1][0])[:60]:
                    _PROBE_CACHE.pop(k, None)
        return dict(res)
    return None


def _lines_time_info(res, dur):
    lines = (res or {}).get('lines') or []
    out = {'first_time': None, 'last_time': None, 'lyric_span': None, 'duration': round(dur, 1) if dur else None}
    if lines:
        try:
            ts = [float(x[0]) for x in lines]
            out['first_time'] = round(min(ts), 1)
            out['last_time'] = round(max(ts), 1)
            out['lyric_span'] = round(out['last_time'] - out['first_time'], 1)
        except Exception:
            pass
    return out


# ----------------------------------------------------------------------------
# W61-F1：缓存歌词「标题/语种/时长/版本」一致性体检（错配兜底，只收紧不放宽）
# ----------------------------------------------------------------------------
_LYRIC_LIB_SOURCES = ('netease', 'kugou', 'kuwo', 'migu', 'lrclib')


def _lyric_cache_suspect(cached, item, queries=None, dur=0.0):
    """纯函数：缓存歌词是否疑似错配（suspect）。返回 (suspect, reason)。

    仅在「歌名与视频标题不相关」且「语种或时长/行数异常」同时成立时判 suspect（保守，避免误杀 AI 翻唱/标题党）；
    手动固化/识曲手动确认/纯音乐/鬼畜/裁剪子集等既有结论一律不推翻。
    """
    if not isinstance(cached, dict) or not cached.get('ok'):
        return False, ''
    if str(cached.get('source') or '') not in _LYRIC_LIB_SOURCES:
        return False, ''
    if (cached.get('manual_aligned') or cached.get('smart_verified') or cached.get('manual_q')
            or cached.get('song_id_applied') or cached.get('confirmed_by_user')
            or cached.get('instrumental') or cached.get('instrumental_conflict')
            or cached.get('subset_extracted') or cached.get('meme')):
        return False, ''
    lines = cached.get('lines') or []
    if len(lines) < 4:
        return False, ''
    item = item if isinstance(item, dict) else {}
    if queries is None:
        try:
            queries = _queries_for(item, '')
        except Exception:
            queries = []
    names = []
    for k in ('song_name', 'title', 'match'):
        v = str(cached.get(k) or '').strip()
        if v and v not in names:
            names.append(v)
    for v in list(names):
        if ' - ' in v:
            for seg in v.split(' - ', 1):
                seg = seg.strip()
                if seg and seg not in names:
                    names.append(seg)
    title_blob = ''
    try:
        title_blob = _norm(' '.join(str(item.get(k) or '') for k in ('title', 'main_title', 'part', 'part_title')))
    except Exception:
        title_blob = ''
    title_rel = False
    for nm in names:
        if not nm:
            continue
        try:
            ok_n, _ns = song_name_relevant(nm, item, queries=queries)
        except Exception:
            ok_n = False
        if ok_n:
            title_rel = True
            break
        try:
            nn = _norm(nm)
            if len(nn) >= 2 and title_blob and nn in title_blob:
                title_rel = True
                break
        except Exception:
            pass
    if title_rel:
        return False, ''
    hint = ''
    try:
        hint = _title_lang_hint(item)
    except Exception:
        hint = ''
    kana_bad = bool(hint == 'zh' and _is_kana_dominant_lines(lines))
    try:
        dur_v = float(dur or item.get('duration') or 0.0)
    except Exception:
        dur_v = 0.0
    try:
        last_t = float(_lines_last_time(lines) or 0.0)
    except Exception:
        last_t = 0.0
    dur_bad = False
    if dur_v > 0 and last_t > 0:
        if last_t > dur_v * 1.6 + 15.0 or last_t < dur_v * 0.25:
            dur_bad = True
    if dur_v >= 150 and len(lines) < 8:
        dur_bad = True
    if not (kana_bad or dur_bad):
        return False, ''
    why = []
    if kana_bad:
        why.append('假名/日文歌词为主但视频标题是中文歌名')
    if dur_bad:
        why.append('行数/末行时间与视频时长不符(last=%.0fs,dur=%.0fs,lines=%d)' % (last_t, dur_v, len(lines)))
    return True, '标题不相关(%s)且%s' % ('/'.join(names[:2]), '、'.join(why))


def _mark_cache_suspect(key, cached, reason):
    """把疑似错配的旧缓存写入 <key>.suspect.json 旁路标记（留证，不直接显示错歌词）。"""
    try:
        p = os.path.join(LYRIC_DIR, _safe_key(key) + '.suspect.json')
        with open(p, 'w', encoding='utf-8') as f:
            json.dump({
                'key': key, 'ts': time.time(), 'reason': str(reason or '')[:240],
                'source': str((cached or {}).get('source') or ''),
                'match': str((cached or {}).get('match') or ''),
                'song_name': str((cached or {}).get('song_name') or ''),
                'lines_count': len((cached or {}).get('lines') or []),
                'last_time': _lines_last_time((cached or {}).get('lines') or []),
                'lyric_ver': (cached or {}).get('lyric_ver'),
            }, f, ensure_ascii=False)
        return p
    except Exception:
        return ''


def probe_sources(item, q='', only=None, manual=False):
    """src=list 或多选 src=a,b,c：并发探测所选源，返回可用性/行数/歌词时长/时间轴覆盖率。manual=True 仅手动面板只读探测，放宽自动语种版本拦截。"""
    key = item.get('key') or item.get('bvid') or ''
    queries = _queries_for(item, q)
    dur = _it_dur(item)
    chosen = [x for x in PROVIDER_ORDER if (not only or x[0] in only)]
    out = {pid: {'id': pid, 'name': name, 'ok': False, 'count': 0, 'has_time': True,
                 'time_ok': False, 'match': '', 'coverage': None, 'reason': '查询超时',
                 'first_time': None, 'last_time': None, 'lyric_span': None,
                 'duration': round(dur, 1) if dur else None}
           for pid, name, _ in chosen}
    t0 = time.time()
    ex = ThreadPoolExecutor(max_workers=max(1, len(chosen)))
    def _prov_job(p):
        if manual:
            _PROBE_MANUAL_TLS.manual = True
        try:
            return _run_provider_cached(p, item, queries, False)
        finally:
            _PROBE_MANUAL_TLS.manual = False
    futs = {ex.submit(_prov_job, pid): pid for pid, _, _ in chosen}
    try:
        for fut in as_completed(futs, timeout=32):
            pid = futs[fut]
            try:
                res = fut.result()
            except Exception as e:
                out[pid]['reason'] = '源异常：' + str(e)[:60]
                continue
            if not res or not res.get('lines'):
                out[pid]['reason'] = '未搜到匹配歌词'
                if pid == 'bcut':
                    try:
                        import cloud_asr as cmod
                        st = cmod.status(key)
                        out[pid]['cloud_state'] = st.get('state') or 'idle'
                        if st.get('state') in cmod.ACTIVE_STATES:
                            out[pid]['generating'] = True
                            out[pid]['reason'] = st.get('stage') or '云端生成中'
                        elif st.get('state') == 'error':
                            out[pid]['reason'] = st.get('error') or '上次云生成失败，可重试'
                        elif _bcut_ja_skip(item):
                            out[pid]['reason'] = '疑似日语歌，中文模型易谐音（仍可手动试）'
                        else:
                            out[pid]['reason'] = '尚未生成 · 点击立即云识别'
                    except Exception:
                        out[pid]['reason'] = '尚未生成 · 点击立即云识别'
                elif pid == 'bitran':
                    out[pid]['reason'] = '该视频无平台 AI 翻译轨'
                continue
            ht = bool(res.get('has_time', True))
            ok_v, why = _validate_lines(res['lines'], _eff_dur(res, dur), True) if ht else (True, '')
            last_t = max(float(x[0]) for x in res['lines'])
            out[pid].update({
                'ok': True,
                'count': len(res['lines']),
                'has_time': ht,
                'time_ok': ok_v,
                'match': res.get('match') or '',
                'coverage': round(last_t / dur, 2) if dur else None,
                'reason': why if not ok_v else ('纯文本无时间轴' if not ht else ''),
            })
            out[pid].update(_lines_time_info(res, dur))
    except Exception:
        pass
    finally:
        ex.shutdown(wait=False, cancel_futures=True)
    order = [out[x[0]] for x in chosen]
    return {'ok': True, 'src': 'list', 'q': q or '', 'took': round(time.time() - t0, 1), 'sources': order}


def _meme_auto_result(item, cur=None):
    """鬼畜/电音/meme 视频自动取词（W15-A）：优先本机/平台 ASR 原句，绝不套无关曲库原词。

    - 已有可信音频来源缓存(asr_local/asr/bcut/bilibili/smart_mix) → 复用并标注 meme/unreliable；
    - 否则读取本机已有 ASR 缓存文件 → 以原句作为字幕（标注不可靠/可能空耳）；
    - 再没有 → 返回 meme_unreliable 提示（lines=[]），不硬塞伪歌词，等待人工「生成字幕」跑 ASR。
    """
    key = str((item or {}).get('key') or (item or {}).get('bvid') or '')
    info = detect_meme_video(item) or {}
    kind = info.get('kind') or '鬼畜/电音/meme'
    title = str((item or {}).get('title') or key)
    note = '鬼畜/电音/meme 视频（%s）：曲库原词不适用，不套无关原词' % kind
    if isinstance(cur, dict) and cur.get('ok') and cur.get('lines') and str(cur.get('source') or '') in ('asr_local', 'asr', 'bcut', 'bilibili', 'smart_mix'):
        out = dict(cur)
        out.update({'ok': True, 'cached': True, 'meme': True, 'meme_kind': kind, 'unreliable': True,
                    'meme_note': note + '；当前为本曲音频来源字幕（可能含空耳）',
                    'notice': '鬼畜/电音/meme 视频：已使用本曲音频来源字幕（可能含空耳）'})
        if 'meme' and out.get('source') in ('bcut', 'bilibili'):
            out['unreliable'] = True
        return out
    lines = []
    tag = ''
    raw_lines, src_tag = _asr_cached_lines(item)
    for x in (raw_lines or []):
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        try:
            t = float(x[0])
        except Exception:
            continue
        txt = str(x[1] or '').strip()
        if not txt or _is_stock_asr_line(txt):
            continue
        lines.append([round(t, 2), txt[:500]])
        tag = src_tag
    if len(lines) >= 2:
        is_local = tag in ('linewise_asr', 'local_asr', 'anchor_asr', 'asr')
        return {
            'ok': True, 'key': key,
            'source': 'asr_local' if is_local else 'bcut',
            'source_name': '本机 ASR 原句（鬼畜/meme）' if is_local else '平台/云端 ASR 原句（鬼畜/meme）',
            'match': title, 'title': title, 'lines': lines, 'has_time': True, 'time_ok': True,
            'meme': True, 'meme_kind': kind, 'unreliable': True,
            'notice': '鬼畜/电音/meme 视频：已使用%s ASR 原句（可能含空耳），未套用曲库原词' % ('本机' if is_local else '平台'),
            'meme_note': note, 'align_note': note + '；ASR 原句来自视频音频',
        }
    notice = '鬼畜/电音/meme 视频：曲库歌词不可靠，未套用无关原词；可点「生成字幕」获取本机 ASR 原句'
    return {
        'ok': True, 'key': key, 'source': 'meme_unreliable', 'source_name': '鬼畜/meme（歌词不可靠）',
        'match': title, 'title': title, 'lines': [], 'phonetics': [], 'has_time': True, 'time_ok': False,
        'meme': True, 'meme_kind': kind, 'unreliable': True, 'notice': notice,
        'meme_note': note, 'smart_note': notice, 'align_note': note,
    }


def _instrumental_conflict_result(item, key=None):
    """识曲为 Instrumental/伴奏版、视频却是翻唱/中文版等人声版本：返回不套用歌词的提示结果（W15-A）。"""
    k = str(key or (item or {}).get('key') or (item or {}).get('bvid') or '')
    info = _songid_info(item) or {}
    song_info = _song_info_public(item) or {kk: info.get(kk) for kk in ('title', 'artist', 'album', 'release', 'cover', 'origin_text') if info.get(kk)}
    disp = ('%s - %s' % (song_info.get('title') or '', song_info.get('artist') or '')).strip(' -')
    notice = ('识曲匹配到纯音乐/伴奏版本「%s」，与视频标题的人声版本不一致；未套用不相干的曲库歌词，可手动选源或点「生成字幕」' % (disp or '未知曲目'))
    return {
        'ok': True, 'key': k, 'cached': False,
        'source': 'instrumental_conflict', 'source_name': '识曲为纯音乐版本（与视频人声版本不一致）',
        'match': disp or str((item or {}).get('title') or k),
        'title': str((item or {}).get('title') or k), 'display_title': '暂不套用识曲歌词',
        'lines': [], 'phonetics': [], 'has_time': True, 'time_ok': False,
        'instrumental_conflict': True, 'song_info': song_info,
        'notice': notice, 'align_note': '识曲版本为纯音乐/伴奏，原版人声歌词不适用于本视频；不硬配词',
        'song_id_applied': False, 'smart_pending': False,
    }


def _get_lyrics_core(item, src='auto', q=None, force=False):
    if not item:
        return {'ok': False, 'error': '曲目不存在'}
    key = item.get('key') or item.get('bvid') or ''
    src = (src or 'auto').lower()
    q = (q or '').strip()
    dur = _it_dur(item)

    if src == 'list':
        return probe_sources(item, q)
    if ',' in src:
        ids = [s for s in src.split(',') if s in PROVIDER_MAP]
        if not ids:
            return {'ok': False, 'error': '未选择歌词平台'}
        return probe_sources(item, q, only=ids)

    queries = _queries_for(item, q)
    use_cache = (src == 'auto' and not q and not force)
    _meme_info = detect_meme_video(item)
    _is_meme = bool(_meme_info.get('is_meme'))

    if use_cache:
        cached = _read_cache(key)
        # 旧规则曾因标题/标签带 BGM 误存为纯音乐：按收紧后的规则不再符合纯音乐时丢弃旧纯音乐缓存；
        # W15-A：带明确证据（识曲/ASR无人声/制作名单）的纯音乐缓存保留，不再被标题不符翻回。
        if cached and (cached.get('source') == 'instrumental' or cached.get('instrumental')):
            if not (_is_instrumental_like(item) or cached.get('instrumental_evidence')):
                cached = None
            else:
                # W16-L：缓存 ASR 实测有持续人声（带人声的 Remix/翻唱版标题含 BGM 但真唱）→ 纯音乐缓存不成立，重新匹配
                try:
                    _voc_ev, _voc_why = _asr_cached_vocal_evidence(item)
                except Exception:
                    _voc_ev, _voc_why = None, ''
                if _voc_ev is False:
                    app.log('pure cache dropped: ASR vocal evidence', key, _voc_why[:80])
                    cached = None
        # 鬼畜/meme：旧缓存若是曲库原词（非本曲音频来源）自动路径一律不采用，改走 ASR 原句/明确不可靠
        if cached and _is_meme and str(cached.get('source') or '') not in (
                'asr_local', 'asr', 'bcut', 'bilibili', 'smart_mix', 'meme_unreliable', 'instrumental'):
            cached = None
        # 识曲为纯音乐/伴奏版但视频是人声翻唱版本：识曲歌词（原版人声词）与原视频不符 → 不套用，明确提示
        if cached and cached.get('ok') and (cached.get('instrumental_conflict') or cached.get('song_id_applied')):
            _ci = None
            if cached.get('instrumental_conflict'):
                _ci = _songid_info(item) or {'title': (cached.get('song_info') or {}).get('title') or '', 'artist': (cached.get('song_info') or {}).get('artist') or '', 'album': (cached.get('song_info') or {}).get('album') or '', 'instrumental': True}
            else:
                _ci = _songid_conflict_info(item, cached)
            if _ci:
                _si_pub = _song_info_public(item) or {'title': _ci.get('title') or '', 'artist': _ci.get('artist') or '', 'album': _ci.get('album') or '', 'instrumental': True}
                _conf = {
                    'ok': True, 'key': key, 'cached': True,
                    'source': 'instrumental_conflict', 'source_name': '识曲为纯音乐版本（与视频人声版本不一致）',
                    'match': ('%s - %s' % (_si_pub.get('title') or '', _si_pub.get('artist') or '')).strip(' -') or str((item or {}).get('title') or key),
                    'title': str((item or {}).get('title') or key), 'display_title': '暂不套用识曲歌词',
                    'lines': [], 'phonetics': [], 'has_time': True, 'time_ok': False,
                    'instrumental_conflict': True, 'song_info': _si_pub,
                    'notice': '识曲匹配到纯音乐/伴奏版本（%s），与视频标题的人声版本不一致；未套用不相干的曲库歌词，可手动选源或点「生成字幕」' % ((' '.join([_si_pub.get('title') or '', _si_pub.get('artist') or ''])).strip()),
                    'align_note': '识曲版本为纯音乐/伴奏，原版人声歌词不适用于本视频；不硬配词',
                    'song_id_applied': False,
                }
                try:
                    _write_cache(key, dict(_conf, cached=False))
                except Exception:
                    pass
                return _conf
        # 纯音乐提示 / 鬼畜不可靠 / 本曲 ASR 原句缓存：直接复用并以当前识曲信息刷新提示字段
        if cached and cached.get('ok') and (
                cached.get('source') == 'instrumental' or cached.get('instrumental')
                or _is_meme or cached.get('meme') or cached.get('source') == 'meme_unreliable'
                or cached.get('source') == 'lyrics_unreliable'
                or cached.get('source') == 'instrumental_conflict' or cached.get('instrumental_conflict')):
            out = dict(cached)
            out.update({'cached': True, 'key': key})
            if out.get('source') == 'instrumental' or out.get('instrumental'):
                out['lines'] = []
                out['phonetics'] = []
                out['instrumental'] = True
                out['is_instrumental'] = True
                out['notice'] = out.get('notice') or '纯音乐（无唱词）'
                out['display_title'] = out.get('display_title') or '纯音乐'
                if not out.get('song_info'):
                    out['song_info'] = _song_info_public(item)
                out['smart_pending'] = False
            if _is_meme:
                out['meme'] = True
                out['meme_kind'] = out.get('meme_kind') or _meme_info.get('kind') or '鬼畜/电音/meme'
                out['unreliable'] = True
                if not out.get('notice'):
                    out['notice'] = '鬼畜/电音/meme 视频：已使用本曲音频来源字幕（可能含空耳）'
                # 之前只标不可靠（无 ASR）；若后续已有本机 ASR 原句缓存，自动升级为 ASR 原句
                if out.get('source') == 'meme_unreliable':
                    try:
                        _fresh_m = _meme_auto_result(item, None)
                    except Exception:
                        _fresh_m = None
                    if isinstance(_fresh_m, dict) and _fresh_m.get('lines'):
                        _fresh_m.update({'key': key, 'lyric_ver': LYRIC_CACHE_VER, 'cached': False})
                        try:
                            _write_cache(key, dict(_fresh_m, cached=False))
                        except Exception:
                            pass
                        return _fresh_m
            out['cached'] = True
            return out
        # 本地识别缓存若已存在更新/现成的云字幕或平台字幕，不再粘着本地缓存（本地优先级后置）
        try:
            if cached is not None and cached.get('source') == 'asr':
                bp = os.path.join(LYRIC_DIR, _safe_key(key) + '.bcut.json')
                if os.path.exists(bp):
                    cached = None
        except Exception:
            pass
        # W61-F1：缓存歌词「标题/语种/时长」一致性体检：与视频标题不相关且语种/时长异常 → 标 suspect 并回退按标题重新匹配
        try:
            if cached is not None and cached.get('ok'):
                _sus_c, _sus_why = _lyric_cache_suspect(cached, item, queries, dur)
                if _sus_c:
                    try:
                        _mark_cache_suspect(key, cached, _sus_why)
                    except Exception:
                        pass
                    app.log('lyric cache suspect, re-match:', key, _sus_why[:140])
                    try:
                        _ml_log('lyric', '歌词缓存疑似错配（已回退重配）',
                                'key=%s；%s' % (key, _sus_why[:140]), status='warn')
                    except Exception:
                        pass
                    cached = None
        except Exception:
            pass
        # 缓存内容体检：非手动/非智能核验的曲库缓存若与本机 ASR 文本明显不符，失效重选（防同名错配长驻）
        try:
            if (cached is not None and cached.get('ok') and not cached.get('manual_aligned')
                    and not cached.get('smart_verified') and not cached.get('manual_q')
                    and str(cached.get('source') or '') in ('netease', 'kugou', 'kuwo', 'migu', 'lrclib')):
                _at_c = _asr_text_lines(item)
                if len(_at_c) >= 4:
                    _cf_c, _ = asr_script_conflict(cached.get('lines') or [], _at_c, _cached_asr_lang(item), item=item)
                    _unrel_c, _ = asr_lang_mismatch(cached.get('lines') or [], _at_c, item)
                    if not _cf_c and not _unrel_c:
                        _rc_c, _av_c, _ = _asr_match_info(cached.get('lines') or [], _at_c)
                        _stored_c = cached.get('asr_match')
                        _stored_v = None
                        try:
                            if _stored_c is not None and str(_stored_c) != '':
                                _stored_v = float(_stored_c)
                        except Exception:
                            _stored_v = None
                        if ((_stored_v is not None and _stored_v < 0.20)
                                or (_stored_v is None and _rc_c < 0.16 and _av_c < 0.14)
                                or (_rc_c < 0.12 and _av_c < 0.10)):
                            app.log('lyric cache content mismatch, re-match:', key,
                                    'asr_ratio=%.2f avg=%.2f stored=%s' % (_rc_c, _av_c, _stored_v))
                            cached = None
        except Exception:
            pass
        if cached is not None and cached.get('ok') and cached.get('lyric_ver') == LYRIC_CACHE_VER:
            _c_lines_v = cached.get('lines') or []
            if cached.get('subset_extracted') and len(_c_lines_v) >= 4:
                # W17-L：翻唱/裁剪/剪辑版抽取子集已按本曲人声定位，行数/末行早于整曲时长不代表短版，不再触发重配
                ok_v = True
            else:
                ok_v, _ = _validate_lines(_c_lines_v, _eff_dur(cached, dur), cached.get('has_time', True),
                                          min_ratio=regular_cover_min_ratio(item, _eff_dur(cached, dur)))
            if ok_v:
                out = dict(cached)
                if out.get('linewise_aligned'):
                    out['linewise_pending'] = False
                elif (not q and out.get('source') in ('netease', 'kugou', 'kuwo', 'migu', 'lrclib')
                        and not out.get('instrumental') and not _is_instrumental_like(item)
                        and not out.get('asr_lang_mismatch') and not out.get('cover_linear_fit')
                        and not out.get('subset_extracted')
                        and not re.search(r'(串烧|歌曲合集|热歌合集|经典合集|连唱|medley)', str(item.get('title') or ''), re.I)):
                    try:
                        if len(_lw_read_cached_chars(key, dur)) >= 30:
                            nl_c, note_c, info_c = _align_lines_linewise(out.get('lines') or [], item, dur, allow_run=False)
                            if nl_c is not None and info_c.get('applied'):
                                out['lines'] = nl_c
                                out['linewise_aligned'] = True
                                out['linewise_pending'] = False
                                out['linewise_info'] = info_c
                                out['align_note'] = note_c
                                out['time_ok'] = True
                                if info_c.get('subset_extracted') or out.get('subset_extracted'):
                                    out['subset_extracted'] = True
                                    out['subset_removed'] = int(info_c.get('subset_removed') or 0)
                                out.update(_lines_time_info(out, dur))
                                _attach_phonetics(out)
                                try:
                                    _write_cache(key, dict(out, cached=False))
                                except Exception:
                                    pass
                        else:
                            _lw_kick_background(item, key, out.get('source'), out.get('took'))
                            out['linewise_pending'] = True
                    except Exception:
                        pass
                out['cached'] = True
                out['key'] = key
                # W16-L：缓存行时间与 first/last/span 元数据不一致时自愈（如人工/修复改行后遗留旧轴元数据）
                try:
                    _ti_sh = _lines_time_info(out, dur)
                    if (out.get('lines') and (out.get('first_time') is None or out.get('last_time') is None
                                              or abs(float(out.get('first_time') or 0) - float(_ti_sh['first_time'] or 0)) > 1.5
                                              or abs(float(out.get('last_time') or 0) - float(_ti_sh['last_time'] or 0)) > 1.5)):
                        out.update(_ti_sh)
                        out['time_meta_repaired'] = True
                        try:
                            _write_cache(key, dict(out, cached=False))
                        except Exception:
                            pass
                except Exception:
                    pass
                _attach_phonetics(out)
                if out.get('phon_ver') != cached.get('phon_ver'):
                    _write_cache(key, out)
                return out
        # W15-A：鬼畜/电音/meme 自动路径优先本机 ASR 原句或明确不可靠，绝不套无关曲库原词
        if _is_meme:
            mres = _meme_auto_result(item, cached if isinstance(cached, dict) else None)
            mres['lyric_ver'] = LYRIC_CACHE_VER
            mres['key'] = key
            mres.setdefault('queries', queries[:3])
            mres.setdefault('tried', [])
            mres.setdefault('phonetics', [])
            if mres.get('ok') and not mres.get('cached'):
                try:
                    _write_cache(key, dict(mres, cached=False))
                except Exception:
                    pass
            return mres
        # W15-A：识曲到纯音乐/伴奏版但视频是人声翻唱版本 → 不套用识曲歌词，给出版本不一致提示
        try:
            if _songid_conflict_info(item, {'song_id_applied': True}):
                _conf = _instrumental_conflict_result(item, key)
                _conf['lyric_ver'] = LYRIC_CACHE_VER
                try:
                    _write_cache(key, dict(_conf, cached=False))
                except Exception:
                    pass
                return _conf
        except Exception:
            pass
        # W15-A：判定纯音乐/无人声（标题/分区/识曲/缓存ASR无持续人声/仅制作名单）→ 不硬配词，返回「纯音乐」提示+识曲歌名/专辑/作者
        try:
            _ev_inst, _ev_str, _ev_why = _instrumental_evidence(item, cached if isinstance(cached, dict) else None)
        except Exception:
            _ev_inst, _ev_str, _ev_why = False, '', ''
        if _ev_inst:
            _inst_note = _ev_why if 'asr_no_vocal' in (_ev_str or '') else ''
            pm = _pure_music_subtitle(item, dur, evidence=_ev_str, note=_inst_note)
            pm.update({'key': key, 'lyric_ver': LYRIC_CACHE_VER, 'queries': queries[:3],
                       'tried': [{'id': 'instrumental', 'ok': True, 'reason': 'pure music evidence=%s' % (_ev_str or 'title')}],
                       'cached': False})
            try:
                pm.update(_lines_time_info(pm, dur))
            except Exception:
                pass
            try:
                _write_cache(key, dict(pm, cached=False))
            except Exception:
                pass
            return pm

    if src != 'auto':
        if src not in PROVIDER_MAP:
            return {'ok': False, 'key': key, 'error': '未知歌词源：' + src,
                    'available': [p for p, _, _ in PROVIDER_ORDER]}
        # W24 纯音乐默认保护（用户未输入手动搜索词 q 时）：曲库源不硬配唱词，防同歌手其它英文歌误出
        if (not q and src in ('netease', 'kugou', 'kuwo', 'migu', 'lrclib')
                and _is_instrumental_like(item) and not _is_karaoke_bgm(item)):
            _ev_i2, _ev_s2, _ev_w2 = False, 'title', ''
            try:
                _ev_i2, _ev_s2, _ev_w2 = _instrumental_evidence(item, None)
            except Exception:
                pass
            pm2 = _pure_music_subtitle(item, dur, evidence=_ev_s2 or 'title',
                                       note=(_ev_w2 if 'asr_no_vocal' in (_ev_s2 or '') else ''))
            pm2.update({'key': key, 'lyric_ver': LYRIC_CACHE_VER, 'cached': False, 'smart_pending': False})
            try:
                _write_cache(key, dict(pm2, cached=False))
            except Exception:
                pass
            return pm2
        try:
            res = _run_provider_cached(src, item, queries)
        except Exception as e:
            app.log('lyric provider %s error:' % src, repr(e)[:120])
            res = None
        if res and res.get('lines') and not q and src in ('netease', 'kugou', 'kuwo', 'migu', 'lrclib'):
            # W24 仅歌手名撞车守卫（用户点曲库 Tab 未给手动词 q 时）：候选只命中歌手名而歌名本体不符则拒写缓存
            try:
                import lyric_orchestrator as _orch_ns
                _am_b, _am_w = _orch_ns._artist_only_mismatch(res, item, queries)
                _vm_w = _orch_ns._is_version_mismatch(res, item)
            except Exception:
                _am_b, _am_w, _vm_w = False, '', ''
            if _am_b or _vm_w:
                return {'ok': False, 'key': key, 'source': src, 'lines': [], 'time_ok': False,
                        'error': _am_w or _vm_w, 'reason': 'artist_only_or_version_mismatch'}
        if res and res.get('lines'):
            ht = bool(res.get('has_time', True))
            ok_v, why = _validate_lines(res['lines'], _eff_dur(res, dur), True) if ht else (True, '')
            res = dict(res)
            # W79-LyrTool：原平台 LRC 时间轴可信时直接保留原生轴（毫秒级、不剔句）；仅原轴不可信时才做音频重排救援
            if ht and not ok_v and res.get('auto_offset') is None and src not in ('asr', 'bcut'):
                try:
                    al_lines, al_off, al_note, al_ok = manual_audio_align(res['lines'], item, dur, force=True)
                    if al_lines is not None and (al_ok or not ok_v):
                        ok2, why2 = _validate_lines(al_lines, dur, True)
                        if ok2 or (not ok_v and karaoke_relaxed_ok(al_lines, dur)):
                            is_seg = len(al_lines) < len(res['lines']) - 2
                            res['lines'] = al_lines
                            res['auto_offset'] = al_off
                            res['seg_fitted'] = bool(is_seg)
                            res['align_note'] = al_note
                            if ok2 or karaoke_relaxed_ok(al_lines, dur):
                                ok_v, why = True, ''
                except Exception as e:
                    app.log('manual source align err:', repr(e)[:80])
            if ht and res.get('lines'):
                _ov_b, _ov_w = lyric_overrun_bad(res['lines'], _eff_dur(res, dur))
                if _ov_b:
                    ok_v = False
                    why = _ov_w
            res['lyric_ver'] = LYRIC_CACHE_VER
            res['time_ok'] = ok_v or (ht and karaoke_relaxed_ok(res['lines'], dur) and _is_karaoke_bgm(item))
            res['has_time'] = ht
            if why and not res['time_ok']:
                res['reason'] = why
            res['key'] = key
            res['queries'] = [] if q else queries[:3]
            if q:
                # 用户手动输入关键词搜索并应用：记备案并保护缓存不被自动歌名/ASR 体检覆盖
                res['manual_q'] = q
                res['manual_search'] = True
            res.update(_lines_time_info(res, dur))
            _attach_phonetics(res)
            if res['time_ok']:
                try:
                    _write_cache(key, dict(res, cached=False))
                except Exception:
                    pass
            return res
        return {'ok': False, 'source': src, 'key': key, 'need_cloud_gen': (src == 'bcut'),
                'error': ('B站云字幕尚未生成，点「立即生成」由云端实时识别（约十几秒）' if src == 'bcut'
                          else '%s 未找到可用歌词，可换其它源' % PROVIDER_MAP[src][0])}

    t_auto = time.time()
    tried = []
    result = None
    plain_fb = None
    inst_like = _is_instrumental_like(item) and not _is_karaoke_bgm(item)
    # 标题/标签像纯音乐但本机 ASR 已检出持续人声（如俄语翻唱《血液型》/带人声 BGM）时不判纯音乐
    if inst_like:
        try:
            _at_inst = _asr_text_lines(item)
            if len(_at_inst) >= 5 and dur and dur > 0:
                _sp_inst = max(t for t, _x in _at_inst) - min(t for t, _x in _at_inst)
                if _sp_inst >= dur * 0.35:
                    inst_like = False
        except Exception:
            pass
    karaoke_bgm = _is_karaoke_bgm(item)
    # 平台字幕(bilibili)与已生成的本曲云字幕(bcut)同音频源、时间轴最可信，命中即优先采用；
    # 网络 LRC（网易云/酷狗/咪咕/LRCLIB）则全部并发取回后按歌名匹配分与偏移惩罚横向择优，杜绝「先到先得错歌」。
    lrc_ids = ('netease', 'kugou', 'kuwo', 'migu', 'lrclib')
    lrc_pool = []
    bcut_ja = _bcut_ja_skip(item)
    ex = ThreadPoolExecutor(max_workers=len(PROVIDER_ORDER), thread_name_prefix='lyr')
    try:
        futs = []
        for pid, name, _ in PROVIDER_ORDER:
            if pid == 'bcut' and (bcut_ja or inst_like):
                tried.append({'id': pid, 'ok': False, 'reason': '纯音乐/无人声或疑似日语歌跳过自动云转写' if inst_like else '疑似日语歌跳过中文云模型谐音转写'})
                continue
            if pid == 'asr' and inst_like:
                tried.append({'id': pid, 'ok': False, 'reason': '纯音乐跳过本地幻觉识别'})
                continue
            futs.append((pid, name, ex.submit(_run_provider_cached, pid, item, queries)))

        _credits_seen = {'v': False, 'pid': ''}

        def _eval_one(pid, res):
            if not res or not res.get('lines'):
                tried.append({'id': pid, 'ok': False, 'reason': '未命中'})
                return None, 'none'
            # W15-A：只有制作名单/版权声明（作曲/编曲/乐队/制谱/指挥…）没有任何唱词 → 不当歌词，按无人声/纯音乐处理
            try:
                _co, _eff = _credit_only_lines(res.get('lines') or [])
            except Exception:
                _co, _eff = False, 0
            if _co:
                _credits_seen['v'] = True
                _credits_seen['pid'] = pid
                tried.append({'id': pid, 'ok': False, 'reason': '仅曲目制作名单/版权声明（有效唱词 %d 行），无真实歌词' % _eff})
                return None, 'credits'
            ht = bool(res.get('has_time', True))
            res['has_time'] = ht
            if not ht:
                tried.append({'id': pid, 'ok': False, 'reason': '仅纯文本无时间轴'})
                return res, 'plain'
            _vb_why = _candidate_script_version_block(item, res['lines'], str(res.get('match') or ''))
            if _vb_why:
                tried.append({'id': pid, 'ok': False, 'reason': _vb_why})
                return None, 'ver_mismatch'
            _min_ratio = regular_cover_min_ratio(item, dur)
            eff_d = _eff_dur(res, dur)
            ok_v, why = _validate_lines(res['lines'], eff_d, True, min_ratio=_min_ratio)
            # 非手动自动候选先做超尾裁尾/整体比例缩放 rescue，避免好原词被整条丢弃后退化成错词
            if not ok_v and not res.get('manual_aligned') and not res.get('confirmed_by_user') and res.get('auto_offset') is None:
                try:
                    _rl, _rn, _rf = rescue_timeline_lines(res['lines'], eff_d, min_ratio=_min_ratio)
                    if _rl and _rf and _validate_lines(_rl, eff_d, True, min_ratio=_min_ratio)[0] and not lyric_overrun_bad(_rl, eff_d)[0]:
                        res = dict(res)
                        res['lines'] = _rl
                        res.update(_rf)
                        res['align_note'] = ((res.get('align_note') or '') + '；' + _rn).strip('；')
                        ok_v, why = True, ''
                        tried.append({'id': pid, 'ok': True, 'reason': _rn})
                except Exception:
                    pass
            # 歌名相似度高的候选才允许做截短片段拟合对齐（避免错歌靠 +20s 盲偏移硬贴时间轴）
            if not ok_v and res.get('auto_offset') is None and res.get('source') not in ('asr', 'bcut', 'bilibili', 'bitran') and float(res.get('score') or 0) >= 38.0 and (res.get('name_ns') is None or float(res.get('name_ns') or 0) >= 26.0):
                try:
                    al_lines, al_off, al_ok, _rel = _auto_align_with_audio(res['lines'], item, dur)
                    if al_lines is not None:
                        ok2, why2 = _validate_lines(al_lines, dur, True, min_ratio=_min_ratio)
                        if ok2:
                            is_seg = len(al_lines) < len(res['lines']) - 2
                            res['lines'] = al_lines
                            res['auto_offset'] = al_off
                            res['seg_fitted'] = bool(is_seg)
                            res['align_note'] = ('已识别为截短片段：完整版歌词已按音频定位并裁剪片段外内容（偏移 %+0.1fs）' % al_off if is_seg
                                                 else ('已按音频自动对轴 %+0.1fs' % al_off if al_off else ''))
                            ok_v, why = True, ''
                except Exception as e:
                    app.log('auto align fallback err:', repr(e)[:80])
            if ok_v:
                res['time_ok'] = True
                return res, 'ok'
            if karaoke_bgm and karaoke_relaxed_ok(res['lines'], dur) and src_ok_name(res):
                res['time_ok'] = True
                res['bgm_approx'] = True
                res['align_note'] = (res.get('align_note') or '') or '伴奏跟唱歌词（原曲时间轴排布，可在「对轴」微调或点立即自动对轴）'
                return res, 'ok'
            tried.append({'id': pid, 'ok': False, 'reason': why})
            _log_time_reject(pid, why, item)
            return res, 'badtime'

        # 1) 平台字幕与已生成云字幕（顺序：bilibili -> bcut）
        # 非串烧单曲：平台字幕先暂存 plat_first，优先比选原曲 LRC 并做逐句人声打轴；原曲 LRC 无合格候选再退回平台字幕
        plat_first = []
        _is_medley_title = bool(re.search(r'(串烧|歌曲合集|热歌合集|经典合集|连唱|medley)', str(item.get('title') or ''), re.I))
        rest_futs = []
        for pid, name, fut in futs:
            if pid in ('bilibili', 'bcut'):
                if plat_first or result is not None:
                    continue
                try:
                    r0 = fut.result(timeout=25)
                except Exception:
                    r0 = None
                ev, stt = _eval_one(pid, r0)
                if stt == 'ok':
                    if inst_like:
                        ev['instrumental'] = True
                    tried.append({'id': pid, 'ok': True, 'reason': ''})
                    if _is_medley_title or inst_like:
                        result = ev
                        break
                    plat_first.append(ev)
            else:
                rest_futs.append((pid, name, fut))

        # 纯音乐曲目（标题/标签明确纯音乐、无人声或器乐独奏）：平台无字幕时不硬贴网络人声 LRC，直接给干净纯音乐提示
        if result is None and inst_like:
            try:
                _ev_i, _ev_s, _ev_w = _instrumental_evidence(item, None)
            except Exception:
                _ev_i, _ev_s, _ev_w = True, 'title', ''
            pm = _pure_music_subtitle(item, dur, evidence=_ev_s or 'title', note=(_ev_w if 'asr_no_vocal' in (_ev_s or '') else ''))
            pm['queries'] = queries
            pm['tried'] = tried
            pm['key'] = key
            pm['lyric_ver'] = LYRIC_CACHE_VER
            try:
                _write_cache(key, dict(pm, cached=False))
            except Exception:
                pass
            return pm
        # 曲库只返回制作名单（无任何真实唱词）→ 按无人声/纯音乐给出提示，不把名单当歌词
        if result is None and _credits_seen['v']:
            pm = _pure_music_subtitle(item, dur, evidence='credits_only',
                                      note='曲库仅提供制作名单/版权声明，未检出真实唱词，按无人声/纯音乐处理')
            pm['queries'] = queries
            pm['tried'] = tried
            pm['key'] = key
            pm['lyric_ver'] = LYRIC_CACHE_VER
            try:
                _write_cache(key, dict(pm, cached=False))
            except Exception:
                pass
            return pm

        # 2) 平台未命中：收齐网络 LRC 候选横向打分择优（低分错歌/大幅硬偏移不得压过同系列精确 TV size）
        if result is None:
            for pid, name, fut in rest_futs:
                if pid not in lrc_ids:
                    continue
                try:
                    r0 = fut.result(timeout=30)
                except Exception:
                    r0 = None
                # 网络 LRC 若与已有非纯音乐本机识别文本严重不符/语种明显冲突则丢弃，并把内容重合度纳入横向择优
                _ratio_v = None
                _asr_unrel = False
                if r0 and r0.get('lines') and not inst_like:
                    try:
                        _asr_txt = _asr_text_lines(item)
                        if len(_asr_txt) >= 4:
                            _cf_l, _cf_lr = asr_script_conflict(r0['lines'], _asr_txt, _cached_asr_lang(item), item=item)
                            if _cf_l:
                                tried.append({'id': pid, 'ok': False, 'reason': '语种不符：' + _cf_lr})
                                continue
                            # W16-L：ASR 语种误听写（俄语→波兰/拉丁、日语→韩语）时内容重合度不适用，
                            # 不据此否决原词；改由歌名相关性门槛 + 时长覆盖选源，选后按 ASR 人声跨度线性拟合打轴。
                            _unrel_l, _unrel_why = asr_lang_mismatch(r0['lines'], _asr_txt, item)
                            if _unrel_l:
                                r0['asr_lang_mismatch'] = True
                                r0['asr_unreliable_reason'] = _unrel_why
                                _asr_unrel = True
                            else:
                                _ratio, _avg, _off = _asr_match_info(r0['lines'], _asr_txt)
                                r0['asr_match'] = round(_ratio, 2)
                                _ratio_v = _ratio
                                if (_ratio < 0.16 and _avg < 0.14) or (_ratio < 0.12 and _avg < 0.10):
                                    tried.append({'id': pid, 'ok': False, 'reason': '与本机识别文本不符(%.0f%%)' % (_ratio * 100)})
                                    continue
                    except Exception:
                        pass
                ev, stt = _eval_one(pid, r0)
                if stt == 'plain' and plain_fb is None and ev is not None:
                    plain_fb = ev
                if stt == 'ok':
                    sc = float(ev.get('score') or 0)
                    off = abs(float(ev.get('auto_offset') or 0))
                    # 偏移惩罚：超过 3s 的盲对齐显著扣分；超 25s 的截断硬贴基本视为可疑错歌
                    off_pen = max(0.0, off - 3.0) * 1.2
                    if off > 25.0:
                        off_pen += 25.0
                    rank = sc - off_pen + _lrc_orig_rank_bonus(ev, item, queries, len(r0.get('lines') or []), dur)
                    if _ratio_v is not None:
                        rank += float(_ratio_v) * 70.0
                    try:
                        _lt_v = float(max(float(x[0]) for x in (ev.get('lines') or [[0]]) if isinstance(x, (list, tuple)) and x) or 0)
                        ev['_cov_ratio'] = round(_lt_v / dur, 3) if dur else 0.0
                    except Exception:
                        ev['_cov_ratio'] = 0.0
                    lrc_pool.append((rank, sc, off, pid, ev))
                    tried.append({'id': pid, 'ok': True, 'reason': '候选分%.1f 偏移%.1fs%s' % (sc, off, (' · ASR语种误听写，按歌名/时长选源' if _asr_unrel else ''))})
            if lrc_pool:
                # W16-L 同分选优统一规则：rank 相同 → 歌名真实相关度 name_ns 高者优先 → 覆盖率（span）高者优先
                # → 偏移更小者优先 → 固定源顺序（netease→kugou→kuwo→migu→lrclib），保证结果可复现。
                _pid_order = {p: i for i, p in enumerate(lrc_ids)}
                lrc_pool.sort(key=lambda x: (round(float(x[0]), 3), float((x[4] or {}).get('name_ns') or 0),
                                             float((x[4] or {}).get('_cov_ratio') or 0), -abs(float(x[2] or 0)),
                                             -_pid_order.get(x[3], 9)), reverse=True)
                best_rank, best_sc, best_off, best_pid, best_ev = lrc_pool[0]
                # 歌名真实相关度门槛（name_ns = 对 cand+核心标题候选的最高歌名相似分，满分 56）：
                # 防止时长分/语种分/歌手标签分叠加把无关歌推过线；纯音乐宁用干净纯音乐字幕也不贴错人声歌词。
                name_ns = best_ev.get('name_ns')
                if name_ns is None:
                    name_ns = 30.0 if best_sc >= 65 else 0.0
                name_ns = float(name_ns)
                if inst_like:
                    accept_lrc = ((best_sc >= 48.0 and best_off <= 8.0 and name_ns >= 34.0) or (best_rank >= 62.0 and name_ns >= 40.0))
                else:
                    accept_lrc = (best_sc >= 42.0 and best_off <= 18.0 and name_ns >= 30.0) or (best_sc >= 56.0 and best_rank >= 42.0 and name_ns >= 32.0)
                if accept_lrc:
                    best_ev['time_ok'] = True
                    if inst_like:
                        best_ev['instrumental'] = True
                        if best_ev.get('source_name') and '原曲' not in (best_ev.get('align_note') or ''):
                            best_ev['align_note'] = (best_ev.get('align_note') + ' · ' if best_ev.get('align_note') else '') + '纯音乐改编 · 已匹配原曲歌词'
                    result = best_ev
        if result is None and plat_first:
            result = plat_first[0]

        # 3) 其它源兜底：优先本机 ASR 等真实语音轨；bitran（B站 AI 翻译轨）降为最后兜底，
        #    避免机翻碎轨抢先命中压过本机 ASR 的完整识别结果（W36）
        if result is None:
            bitran_fb = None
            for pid, name, fut in rest_futs:
                if pid in lrc_ids:
                    continue
                if pid == 'asr' and inst_like:
                    continue
                try:
                    r0 = fut.result(timeout=25)
                except Exception:
                    r0 = None
                ev, stt = _eval_one(pid, r0)
                if stt == 'ok':
                    if pid == 'bitran':
                        if bitran_fb is None:
                            bitran_fb = ev
                        continue
                    result = ev
                    break
                if stt == 'plain' and plain_fb is None and ev is not None:
                    plain_fb = ev
            if result is None and bitran_fb is not None:
                result = bitran_fb
    finally:
        ex.shutdown(wait=False, cancel_futures=True)

    if result is None and plain_fb is not None and not inst_like:
        result = plain_fb
        result['plain_only'] = True
        result['note'] = '仅找到纯文本歌词（无时间轴，不随歌曲滚动）'

    if result is None and inst_like:
        try:
            _ev_i, _ev_s, _ev_w = _instrumental_evidence(item, None)
        except Exception:
            _ev_i, _ev_s, _ev_w = True, 'title', ''
        result = _pure_music_subtitle(item, dur, evidence=_ev_s or 'title', note=(_ev_w if 'asr_no_vocal' in (_ev_s or '') else ''))

    if result is None:
        reasons = '；'.join('%s:%s' % (t['id'], t['reason']) for t in tried if t.get('reason'))
        result = {
            'ok': False, 'source': '', 'key': key,
            'error': '自动换源暂未找到时间轴合格的歌词（' + reasons[:140] + '）',
        }
    out = dict(result)
    out['lyric_ver'] = LYRIC_CACHE_VER
    out['key'] = key
    out['queries'] = [] if q else queries[:3]
    out['tried'] = tried
    out['took'] = round(time.time() - t_auto, 2)

    # W16-L：ASR 语种误听写（俄语原词被写成波兰/拉丁音译、日语原词被写成韩语）或候选时间轴明显短于
    # 本曲人声跨度时，用 ASR 有效人声跨度对原词做线性拟合（只改时间不改字），并标注可「按词重打轴」校准。
    try:
        if (out.get('ok') and out.get('lines') and not inst_like and dur
                and out.get('source') not in ('asr_local', 'asr', 'bcut', 'bilibili', 'smart_mix', 'instrumental')):
            _asr_txt2 = _asr_text_lines(item)
            if len(_asr_txt2) >= 4:
                _unrel2, _unrel_why2 = asr_lang_mismatch(out['lines'], _asr_txt2, item)
                _vf, _vl, _vn = asr_vocal_span(_asr_txt2, dur)
                try:
                    _lts2 = [float(x[0]) for x in out['lines'] if isinstance(x, (list, tuple)) and x]
                    _lf, _ll = (min(_lts2), max(_lts2)) if _lts2 else (0.0, 0.0)
                except Exception:
                    _lf, _ll = 0.0, 0.0
                _need_fit, _fit_reason = False, ''
                if _unrel2 and _vf is not None and _vl is not None:
                    _need_fit = True
                    _fit_reason = 'ASR 语种误听写（%s），按本曲人声段 %.1f~%.1fs 线性拟合原词时间轴' % (_unrel_why2, _vf, _vl)
                elif (_vf is not None and _vl is not None and _ll > _lf and _ll / float(dur) < 0.65):
                    _sc_est = (_vl - _vf) / max(0.1, _ll - _lf)
                    if _sc_est >= 1.05:
                        _need_fit = True
                        _fit_reason = '候选时间轴仅到 %.0fs/%.0fs，按本曲人声段 %.1f~%.1fs 线性拟合原词时间轴' % (_ll, dur, _vf, _vl)
                if _need_fit:
                    _fl, _fs, _fsh, _finfo = fit_lines_to_vocal_span(out['lines'], _asr_txt2, dur)
                    if _finfo.get('applied') and _fl:
                        out['lines'] = _fl
                        out['linear_fit_scale'] = _fs
                        out['linear_fit_shift'] = _fsh
                        out['cover_linear_fit'] = True
                        out['linewise_aligned'] = False
                        out['align_note'] = ((out.get('align_note') or '') + '；' + _fit_reason
                                             + '（倍率 %.3f 偏移 %+.2fs，可用「按词重打轴」精确校准）').strip('；')
    except Exception as _e_fit:
        app.log('asr span linear fit err:', key, repr(_e_fit)[:80])
    # W60：把最终采用的时长与来源写进 align_note（仅分P字段/不可信来源时），便于排查多P总时长误用
    try:
        if out.get('ok') and out.get('lines'):
            _dn_txt = _dur_note(item)
            if _dn_txt and _dn_txt not in str(out.get('align_note') or ''):
                out['align_note'] = ((out.get('align_note') or '') + '；' + _dn_txt).strip('；')
    except Exception:
        pass
    out.update(_lines_time_info(out, dur))
    _attach_phonetics(out)

    # 云端字幕加速：非日语歌在「平台原声轨 / 已生成 bcut 云字幕」未命中时，后台串行触发必剪云识别，
    # 让当前先展示可用歌词（或提示生成中），云识别完成后前端静默无缝替换为本曲真实音频的同源字幕。
    cloud_pending = False
    _cloud_auto_ok = True
    try:
        import lyric_task_manager as _ltm_ca
        _cloud_auto_ok = _ltm_ca.cloud_auto_enabled()
    except Exception:
        pass
    if _cloud_auto_ok and src == 'auto' and not q and out.get('source') not in ('bilibili', 'bcut', 'instrumental', 'netease', 'kugou', 'kuwo', 'migu', 'lrclib') and not bcut_ja and not inst_like:
        try:
            import cloud_asr as cmod
            st0 = cmod.status(key)
            if st0.get('state') in cmod.ACTIVE_STATES:
                cloud_pending = True
            elif _eff_dur(out, dur) <= cmod.MAX_AUTO_DUR or dur <= cmod.MAX_AUTO_DUR or not dur:
                st1 = cmod.start(item, force=False, priority=1)
                if st1.get('state') in cmod.ACTIVE_STATES and not st1.get('skipped'):
                    cloud_pending = True
        except Exception as e:
            app.log('cloud_asr auto kick err:', repr(e)[:80])
    if cloud_pending:
        out['cloud_pending'] = True
        if not out.get('ok'):
            out['error'] = '正在用 B 站云端实时生成本曲字幕（预计十几秒），完成后自动显示…'

    # 逐句打轴（仅非混剪的普通自动模式且选到网络 LRC 原曲歌词时）：
    # 已有本机识别缓存则立即逐句校准；无缓存则后台识别后写回并通知前端无缝刷新。
    lw_pending = False
    lw_music_srcs = ('netease', 'kugou', 'kuwo', 'migu', 'lrclib')
    # W16-L：ASR 语种误听写（俄语→波兰/拉丁、日语→韩语）时逐字字符锚点不可用，跳过内容寻址，
    # 保留按人声跨度线性拟合的时间轴；否则会被音译错字误匹配到错误时间段。
    if (src == 'auto' and not q and result.get('ok') and result.get('source') in lw_music_srcs
            and not inst_like and not out.get('asr_lang_mismatch') and not out.get('cover_linear_fit')):
        try:
            have_chs = len(_lw_read_cached_chars(key, dur)) >= 30
            if have_chs:
                nl_a, note_a, info_a = _align_lines_linewise(out['lines'], item, dur, allow_run=False)
                if nl_a is not None and info_a.get('applied'):
                    out['lines'] = nl_a
                    out['linewise_aligned'] = True
                    out['linewise_pending'] = False
                    out['linewise_info'] = info_a
                    out['align_note'] = note_a
                    if info_a.get('subset_extracted') or out.get('subset_extracted'):
                        out['subset_extracted'] = True
                        out['subset_removed'] = int(info_a.get('subset_removed') or 0)
                    out.update(_lines_time_info(out, dur))
                    _attach_phonetics(out)
            else:
                lw_pending = _lw_kick_background(item, key, out.get('source'), out.get('took'))
        except Exception as e:
            app.log('auto linewise err:', repr(e)[:80])
    if lw_pending:
        out['linewise_pending'] = True

    # W24 非 subset/非手动的新鲜原词：用本机已缓存人声补平中段 >=18s 的大段漏词空档（纯本地 CPU，不触发新 ASR/网络）
    if out.get('ok') and out.get('lines'):
        try:
            out = _fill_interior_vocal_gaps_from_cache(out, item, dur)
        except Exception:
            pass

    # W24 终态超尾守卫：先尝试裁尾/整体比例缩放 rescue，仍不合格才判版本不符（不硬贴也不轻易丢好词）
    if out.get('ok') and out.get('lines') and not out.get('manual_aligned') and out.get('source') in lw_music_srcs:
        _eff_d2 = _eff_dur(out, dur)
        _ov_b2, _ov_w2 = lyric_overrun_bad(out['lines'], _eff_d2)
        if _ov_b2 and not out.get('confirmed_by_user'):
            try:
                _rl2, _rn2, _rf2 = rescue_timeline_lines(out['lines'], _eff_d2, min_ratio=regular_cover_min_ratio(item, dur))
                if _rl2 and _rf2 and not lyric_overrun_bad(_rl2, _eff_d2)[0] and _validate_lines(_rl2, _eff_d2, True, min_ratio=regular_cover_min_ratio(item, dur))[0]:
                    out = dict(out)
                    out['lines'] = _rl2
                    out.update(_rf2)
                    out['align_note'] = ((out.get('align_note') or '') + '；' + _rn2).strip('；')
                    _ov_b2 = False
            except Exception:
                pass
        if _ov_b2:
            out['ok'] = False
            out['time_ok'] = False
            out['timeline_suspect'] = True
            out['reason'] = _ov_w2
            out['error'] = '原曲歌词版本超出本曲片尾（%s），未直接硬贴' % _ov_w2
            app.log('lyric auto rejected by final overrun:', key, _ov_w2)

    # 保证 first_time/last_time 字段与最终 lines 严格同步（杜绝 lines 已裁剪但 last_time 停留旧值误导体检/前端）
    if isinstance(out.get('lines'), list) and out['lines']:
        try:
            out.update(_lines_time_info(out, dur))
            _ensure_phonetics_synced(out)
        except Exception:
            pass

    # 中间态（cloud_pending）与失败结果不写缓存，确保云字幕生成好后直接命中最终结果
    if src == 'auto' and not q and result.get('ok') and not cloud_pending and out.get('ok') and not out.get('timeline_suspect'):
        # W56：B站 AI 翻译轨兜底缓存优先级最低，绝不覆盖已有更高优先级原词缓存；写入时补时间戳/优先级/机器翻译/provenance（BM_W56_DEGRADE=0 回滚原行为）
        _w56_on = str(os.environ.get('BM_W56_DEGRADE', '1') or '1').strip().lower() not in ('0', 'false', 'off', 'no', 'disable', 'disabled')
        _w56_skip_w = False
        if _w56_on:
            try:
                _w56_is_fb = bool(isinstance(out, dict) and (out.get('translate_fallback')
                                                             or (out.get('source') == 'bitran' and out.get('is_translate'))))
                if _w56_is_fb:
                    _w56_prev = _read_cache(key)
                    if isinstance(_w56_prev, dict) and _w56_prev.get('lines') and not (
                            _w56_prev.get('translate_fallback') or _w56_prev.get('source') == 'bitran'):
                        _w56_skip_w = True
                        out = dict(out)
                        out['cache_write_skipped'] = 'W56 译文兜底不覆盖更高优先级原词缓存'
                    else:
                        out = dict(out)
                        out.setdefault('translate_fallback', True)
                        out.setdefault('machine_translated', True)
                        out.setdefault('source_priority', 'fallback_translation')
                        out.setdefault('source_priority_rank', 25)
                        out.setdefault('cache_ver', 'w56-lyr-1')
                        out.setdefault('w56_cache_ver', 'w56-lyr-1')
                        out.setdefault('bitran_fallback_cached_at', round(time.time(), 3))
            except Exception:
                pass
        if not _w56_skip_w:
            _write_cache(key, out)
    return out


# ----------------------------------------------------------------------------
# 候选列表（手动选版本用）与指定候选取歌词
# ----------------------------------------------------------------------------
def _kugou_search_pool(queries, limit=16):
    pool = {}
    for q in queries[:4]:
        try:
            u = ('http://mobilecdn.kugou.com/api/v3/search/song?keyword=%s&page=1&pagesize=10&format=json'
                 % urllib.parse.quote(q))
            j = _http_json_any(u, headers={'Referer': 'https://www.kugou.com/'}, timeout=8)
            info = ((j.get('data') or {}).get('info')) or []
        except Exception:
            continue
        for c in info:
            fn = str(c.get('filename') or '')
            h = c.get('hash')
            if not h or not fn:
                continue
            pool[str(h)] = dict(c, match_name=fn)
    return list(pool.values())[:limit]


def _migu_search_pool(queries, limit=16):
    pool = {}
    for q in queries[:3]:
        try:
            sw = urllib.parse.quote('{"song":1}')
            u = ('https://app.c.nf.migu.cn/MIGUM2.0/v1.0/content/search_all.do?pageNo=1&pageSize=8&searchSwitch=%s&text=%s'
                 % (sw, urllib.parse.quote(q)))
            j = _http_json_any(u, headers={'Referer': 'https://m.music.migu.cn/'}, timeout=8)
            arr = ((j.get('songResultData') or {}).get('result')) or []
        except Exception:
            continue
        for c in arr:
            if c.get('name') and c.get('lyricUrl'):
                pool[str(c.get('id') or c.get('name'))] = c
    return list(pool.values())[:limit]


def _lrclib_search_pool(queries, limit=16):
    pool = {}
    for q in queries[:4]:
        try:
            arr = _http_json_any('https://lrclib.net/api/search?q=' + urllib.parse.quote(q),
                                 headers={'User-Agent': UA, 'Accept': 'application/json'}, timeout=12)
        except Exception:
            continue
        if not isinstance(arr, list):
            continue
        for c in arr[:20]:
            if isinstance(c, dict) and not c.get('instrumental'):
                cid = str(c.get('id') or (c.get('trackName') or '') + str(c.get('duration') or ''))
                pool[cid] = c
    return list(pool.values())[:limit]


def _kg_lyric_of(c):
    try:
        dms = int(float(c.get('duration') or 0) * 1000) if c.get('duration') else 0
        u2 = ('https://krcs.kugou.com/search?ver=1&man=yes&client=mobi&keyword=&duration=%d&hash=%s'
              % (dms, urllib.parse.quote(str(c.get('hash')))))
        j2 = _http_json_any(u2, timeout=8)
        ccands = [x for x in (j2.get('candidates') or []) if x.get('id') and x.get('accesskey')]
    except Exception:
        return None
    for cc in ccands[:2]:
        try:
            u3 = ('https://krcs.kugou.com/download?ver=1&client=pc&id=%s&accesskey=%s&fmt=lrc&charset=utf8'
                  % (urllib.parse.quote(str(cc['id'])), urllib.parse.quote(str(cc['accesskey']))))
            j3 = _http_json_any(u3, timeout=8)
            b64 = j3.get('content') or ''
            if b64:
                ls = _clean_credit_lines(parse_lrc(base64.b64decode(b64).decode('utf-8', 'replace')))
                if len(ls) >= 3:
                    return ls
        except Exception:
            continue
    return None


def _migu_lyric_of(c):
    try:
        txt = _http_bytes(c.get('lyricUrl'), headers={'Referer': 'https://m.music.migu.cn/'}, timeout=8).decode('utf-8', 'replace')
    except Exception:
        return None
    ls = _clean_credit_lines(parse_lrc(txt))
    return ls if len(ls) >= 3 else None


def _lrclib_lyric_of(c):
    sync = c.get('syncedLyrics') or ''
    ls = _clean_credit_lines(parse_lrc(sync)) if sync else []
    if len(ls) >= 3:
        return ls
    # W90：消费端兜底同样走统一解析（内嵌 LRC + 元信息标签剔除）
    ls, _ht = _plain_fallback_lines(c.get('plainLyrics') or '')
    return ls if len(ls) >= 3 else None


def _cand_fetch(pid, song):
    if pid == 'netease':
        return _ne_real_lines(parse_lrc(ne_lyric(song.get('id'))) or [])
    if pid == 'kugou':
        return _kg_lyric_of(song)
    if pid == 'kuwo':
        return _kuwo_lrc(song.get('id'))
    if pid == 'migu':
        return _migu_lyric_of(song)
    if pid == 'lrclib':
        return _lrclib_lyric_of(song)
    return None


def _cand_id(song, pid):
    if pid == 'netease':
        return 'ne:' + str(song.get('id') or '')
    if pid == 'kugou':
        return 'kg:' + str(song.get('hash') or '')
    if pid == 'migu':
        return 'mg:' + str(song.get('id') or song.get('name') or '')
    if pid == 'lrclib':
        return 'lr:' + str(song.get('id') or '')
    return pid + ':' + str(song.get('id') or '')


def _cand_title(song, pid):
    if pid == 'lrclib':
        return ((song.get('trackName') or '') + ' - ' + (song.get('artistName') or '')).strip(' -')
    if pid == 'kugou':
        return str(song.get('match_name') or song.get('filename') or '')
    names = [str(a.get('name') or '') for a in (song.get('artists') or []) if isinstance(a, dict)]
    base = song.get('name') or song.get('title') or ''
    if names:
        return str(base) + ' - ' + ' / '.join([x for x in names if x][:3])
    if song.get('singers'):
        return str(base) + ' - ' + ' / '.join(str((x or {}).get('name') or '') for x in song.get('singers')[:3])
    if song.get('artistName'):
        return str(base) + ' - ' + str(song.get('artistName'))
    return str(base)


def _cand_duration_sec(song, pid):
    if pid == 'netease':
        return int(float(song.get('duration') or song.get('dt') or 0) / 1000.0)
    if pid in ('kugou', 'migu', 'kuwo'):
        return int(float(song.get('duration') or 0))
    if pid == 'lrclib':
        return int(float(song.get('duration') or 0))
    return 0


def _cand_search_pool(pid, queries):
    if pid == 'netease':
        pool = {}
        for q in queries[:6]:
            try:
                for sn in ne_search(q, limit=10):
                    sid = sn.get('id')
                    if sid and sid not in pool:
                        pool[sid] = sn
            except Exception:
                continue
        return list(pool.values())
    if pid == 'kugou':
        return _kugou_search_pool(queries)
    if pid == 'kuwo':
        return _kuwo_search_pool(queries)
    if pid == 'migu':
        return _migu_search_pool(queries)
    if pid == 'lrclib':
        return _lrclib_search_pool(queries)
    return []


def get_candidates(item, pid, q='', limit=20):
    """返回某歌词源的多个候选（含真实歌词时间信息，供前端列出/预览/手动选用）。"""
    pid = (pid or '').strip().lower()
    if pid not in PROVIDER_MAP:
        return {'ok': False, 'error': '未知歌词源：' + pid}
    queries = _queries_for(item, q)
    dur = _it_dur(item)
    pool = _cand_search_pool(pid, queries)
    # 按匹配分排序（同名歌多版本时把时长接近、标题最像的放前面）
    def _sc(sn):
        try:
            if pid == 'kugou':
                nm = str(sn.get('match_name') or sn.get('filename') or '')
                nm = re.split(r'\s+-\s+', nm, maxsplit=1)[1] if ' - ' in nm else nm
                return _name_score(nm, queries[:6]) + _dur_score(float(sn.get('duration') or 0), dur)
            if pid == 'lrclib':
                return _name_score(sn.get('trackName') or '', queries[:6]) + _dur_score(float(sn.get('duration') or 0), dur)
            if pid == 'migu' or pid == 'kuwo':
                return _name_score(sn.get('name') or '', queries[:6]) + _dur_score(float(sn.get('duration') or 0), dur)
            return _score(sn, item, queries[0] if queries else '', queries)
        except Exception:
            return 0.0
    pool.sort(key=_sc, reverse=True)
    want = _item_langs(item)[0] if _item_langs(item) else ''
    out = []
    # W79-LyrTool：候选池取更宽（2 倍窗口，最多 32 条）+ 并发拉取歌词正文（原串行拉 12 个版本需数十秒）
    cand_slice = pool[:min(len(pool), max(limit * 2, 24), 32)]
    fetched = {}
    def _fetch_cand(item_idx):
        idx_c, sn_c = item_idx
        try:
            return idx_c, _cand_fetch(pid, sn_c)
        except Exception:
            return idx_c, None
    try:
        with ThreadPoolExecutor(max_workers=8) as _cex:
            for idx_c, ls_c in _cex.map(_fetch_cand, list(enumerate(cand_slice))):
                fetched[idx_c] = ls_c
    except Exception:
        for idx_c, sn_c in enumerate(cand_slice):
            try:
                fetched[idx_c] = _cand_fetch(pid, sn_c)
            except Exception:
                fetched[idx_c] = None
    for idx_c, sn in enumerate(cand_slice):
        lines = fetched.get(idx_c)
        if not lines or len(lines) < 2:
            continue
        ok_v, why = _validate_lines(lines, dur, True)
        last_t = max(float(x[0]) for x in lines)
        lang = _lang_of_lines(lines)
        out.append({
            'id': _cand_id(sn, pid),
            'title': _cand_title(sn, pid)[:90],
            'artist': (' / '.join([str(a.get('name') or '') for a in (sn.get('artists') or []) if isinstance(a, dict)][:2])
                       if sn.get('artists') else (' / '.join(str((x or {}).get('name') or '') for x in (sn.get('singers') or [])[:2]) if sn.get('singers') else (sn.get('artistName') or ''))),
            'duration': _cand_duration_sec(sn, pid),
            'count': len(lines),
            'time_ok': ok_v,
            'reason': (why if not ok_v else ''),
            'first_time': round(min(float(x[0]) for x in lines), 1),
            'last_time': round(last_t, 1),
            'lang': lang,
            'lang_pref': bool(want and lang == want),
            'score': round(float(_sc(sn)), 1),
        })
        if len(out) >= limit:
            break
    return {'ok': True, 'pid': pid, 'count': len(out), 'prefer_lang': want, 'q': q or '', 'candidates': out}


_ANCHOR_LOCK = threading.Lock()


def _anchor_asr_lines(item):
    """获取音频前 150s 的真实人声识别行（优先读已有完整本机识别缓存；其次 24h 缓存的轻量锚点；否则子进程快速识别）"""
    import sys as _sys
    try:
        import lyric_task_manager as _ltm
        if _ltm.forbid_local_asr() or _ltm.is_current_thread_cancelled(item.get('key') or item.get('bvid')):
            return _asr_text_lines(item)
    except Exception:
        pass
    cached_full = _asr_text_lines(item)
    if len(cached_full) >= 4:
        return cached_full
    if _is_instrumental_like(item) and not _is_karaoke_bgm(item):
        return []
    key = item.get('key') or item.get('bvid') or ''
    if not key:
        return []
    anchor_path = os.path.join(LYRIC_DIR, _safe_key(key) + '.anchor_asr.json')
    try:
        if os.path.isfile(anchor_path) and time.time() - os.path.getmtime(anchor_path) < 86400:
            with open(anchor_path, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if d.get('ok') and len(d.get('lines') or []) >= 4 and str(d.get('model_sig') or '') == _asr_model_sig():
                return [(float(x[0]), str(x[1])) for x in d['lines'] if x and len(x) >= 2]
            if d.get('empty') and str(d.get('model_sig') or '') == _asr_model_sig():
                return []
    except Exception:
        pass
    if not _ANCHOR_LOCK.acquire(blocking=False):
        return []   # 其它线程正在跑锚点识别，本次先走轻量包络，不排队阻塞选词
    try:
        # double-check
        try:
            if os.path.isfile(anchor_path) and time.time() - os.path.getmtime(anchor_path) < 86400:
                with open(anchor_path, 'r', encoding='utf-8') as f:
                    d = json.load(f)
                if d.get('ok') and len(d.get('lines') or []) >= 4 and str(d.get('model_sig') or '') == _asr_model_sig():
                    return [(float(x[0]), str(x[1])) for x in d['lines'] if x and len(x) >= 2]
        except Exception:
            pass
        if _local_asr_block_reason():
            # 本地 ASR 未部署时不拉子进程，直接交由上层纯算法包络对轴兜底
            return []
        src_path = None
        try:
            import cache_media as cm
            src_path = cm.local_audio_path(key)
        except Exception:
            src_path = None
        is_local = bool(src_path and os.path.isfile(src_path))
        if not is_local:
            try:
                pu = app.fetch_playurl(item, aq=30216)
                urls = (pu or {}).get('urls') or []
                src_path = urls[0] if urls else None
            except Exception:
                src_path = None
        if not src_path:
            return []
        dur = _it_dur(item) or 180.0
        max_sec = min(150.0, max(30.0, dur))
        cmd = _asr_anchor_cmd(anchor_path, src_path, int(max_sec), is_local, False, '')
        try:
            with _gpu_heavy_slot('人声锚点识别 ' + str(item.get('title') or key)[:30], kind='asr'):
                pr = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=(120 if _has_cuda_ok() else 100),
                                    env=_asr_child_env(), cwd=_asr_child_cwd(),
                                    creationflags=(0x08000000 if os.name == 'nt' else 0))
            if pr.returncode != 0 and not os.path.isfile(anchor_path):
                app.log('anchor asr rc=%s err=%s' % (pr.returncode, (pr.stderr or b'').decode('utf-8', 'replace')[-240:]))
        except Exception as e:
            app.log('anchor asr run err:', repr(e)[:100])
            return []
        try:
            with open(anchor_path, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if d.get('ok') and len(d.get('lines') or []) >= 4:
                return [(float(x[0]), str(x[1])) for x in d['lines'] if x and len(x) >= 2]
            if str(d.get('code') or '') in ('runtime_missing', 'model_missing'):
                return []
            with open(anchor_path, 'w', encoding='utf-8') as f:
                json.dump({'ok': False, 'empty': True, 'ts': time.time()}, f)
        except Exception:
            pass
        return []
    finally:
        _ANCHOR_LOCK.release()


def _text_vote_offset(lines, anchor):
    """歌词时间 vs 人声识别时间的二维投票：返回 (delta, inlier_count, median_sim)"""
    if not lines or len(anchor) < 4:
        return None, 0, 0.0
    votes = {}
    pairs = []   # (d, sim, ta, tl)
    l_arr = [(float(x[0]), x[1]) for x in lines]
    for ta, atxt in anchor[:45]:
        cands = []
        for tl, ltxt in l_arr:
            if abs(ta - tl) > 45.0:
                continue
            s = _text_sim(atxt, ltxt)
            if s >= 0.30:
                cands.append((s, ta - tl, tl))
        cands.sort(key=lambda z: -z[0])
        for s, d, tl in cands[:3]:
            b = int(round(d))
            votes[b] = votes.get(b, 0.0) + s
            pairs.append((d, s, ta, tl))
    if not votes:
        return None, 0, 0.0
    best_b, best_w = None, 0.0
    for b, w in votes.items():
        sm = w + 0.6 * votes.get(b - 1, 0.0) + 0.6 * votes.get(b + 1, 0.0)
        if sm > best_w or (sm == best_w and (best_b is None or abs(b) < abs(best_b))):
            best_b, best_w = b, sm
    near = [(d, s, ta, tl) for (d, s, ta, tl) in pairs if abs(d - best_b) <= 2.5]
    if not near:
        return None, 0, 0.0
    offs = sorted(p[0] for p in near)
    delta = offs[len(offs) // 2]
    inliers = [p for p in pairs if p[1] >= 0.32 and abs(p[2] - (p[3] + delta)) <= 2.4]
    inliers.sort(key=lambda p: p[0])
    delta2 = inliers[len(inliers) // 2][0] if len(inliers) >= 3 else delta
    avg_sim = sum(p[1] for p in inliers) / max(1, len(inliers))
    return round(delta2, 2), len(inliers), round(avg_sim, 3)


def _clean_shift_lines(lines, delta, dur):
    """纯平移歌词：保留移位后落在 [0.1, dur+2] 的行（丢弃被片头裁掉的句，不把多句挤压叠到同一秒）"""
    out = []
    for x in lines:
        nt = float(x[0]) + delta
        if nt < 0.05 or (dur and nt > dur + 1.5):
            continue
        nx = list(x)
        nx[0] = round(max(0.12, nt), 2)
        if out and nx[0] < out[-1][0] + 0.15:
            continue
        out.append(nx)
    if not out and lines:
        out = _apply_shift_lines(lines, delta)
    return out


def _best_shift_stable(lines, pack, dur, span_max=25.0):
    """包络平移稳定版：只在与全局最高分接近的候选峰中，优先选偏移绝对值最小的峰（避免整句/小节周期跳变）"""
    ts = []
    prev_t = 0.0
    for x in lines:
        t = float(x[0])
        w = 1.0 + min(1.5, max(0.0, (t - prev_t) - 0.5) * 0.4)
        ts.append((t, w))
        prev_t = t
    if len(ts) < 6:
        return 0.0, 0.0, 0.0
    if len(ts) > 130:
        step = len(ts) / 130.0
        ts = [ts[int(i * step)] for i in range(130)]
    first_t, last_t = ts[0][0], max(x[0] for x in ts)
    lo = max(-span_max, 0.2 - first_t)
    hi = min(span_max, (dur - last_t + 8.0) if dur > 30 else span_max)
    if hi <= lo:
        return 0.0, 0.0, 0.0
    avg = pack[1] or 1e-6
    wsum = sum(w for _, w in ts) or 1.0
    scores = []
    s = lo
    while s <= hi + 1e-6:
        sc = sum(_flux_at(pack, t + s) * w for t, w in ts) / (wsum * avg)
        scores.append((round(s, 2), sc))
        s += 0.1
    if not scores:
        return 0.0, 0.0, 0.0
    best_sc = max(sc for _, sc in scores)
    mean_sc = sum(sc for _, sc in scores) / len(scores)
    base_sc = next((sc for s0, sc in scores if abs(s0) < 0.01), mean_sc)
    ref_sc = max(mean_sc, base_sc * 0.9, 1e-6)
    if best_sc / ref_sc < 1.16:
        return 0.0, best_sc, ref_sc
    good = [(abs(s0), -sc, s0) for s0, sc in scores if sc >= 0.90 * best_sc and abs(s0) <= span_max]
    good.sort()
    cand_s = good[0][2]
    # 细调 ±0.2s 但始终不离 cand_s 超过 0.25s
    best_fs, best_fsc = cand_s, best_sc
    for k in range(-5, 6):
        fs = round(cand_s + k * 0.05, 2)
        fsc = sum(_flux_at(pack, t + fs) * w for t, w in ts) / (wsum * avg)
        if fsc > best_fsc:
            best_fsc, best_fs = fsc, fs
    return best_fs, best_fsc, ref_sc


def _lrc_orig_rank_bonus(ev, item, queries, n_lines, dur):
    """在候选分基础上对版本质量微调：惩罚 Remix/变速/翻唱/片段类 LRC，奖励完整歌词与原唱歌手吻合。"""
    bonus = 0.0
    mtxt = str(ev.get('match') or '')
    title_t = str((item or {}).get('title') or '')
    try:
        ver_rules = [
            (r'remix|变速|加速版|慢速版|0\.\d+倍|\d\.\d+x|DJ版|DJ混音', 18.0, r'remix|变速|DJ|加速|慢速'),
            (r'翻唱|翻自|cover', 12.0, r'翻唱|cover'),
            (r'串烧|合集|组曲', 20.0, r'串烧|合集|组曲'),
            (r'剪辑|片段|铃声|cut|short', 14.0, r'剪辑|片段|铃声|short'),
            (r'伴奏|纯音乐|instrumental', 24.0, r'伴奏|纯音乐|instrumental'),
        ]
        for pat, pen, except_pat in ver_rules:
            if re.search(pat, mtxt, re.I) and not re.search(except_pat, title_t, re.I):
                bonus -= pen
        if re.search(r'live|现场', mtxt, re.I) and not re.search(r'live|现场', title_t, re.I):
            bonus -= 8.0
        # 歌手名吻合加分（queries 里非歌名首项的 2~12 字标签/歌手词）
        m_low = mtxt.lower()
        for q in (queries or [])[1:5]:
            qs = str(q or '').strip()
            if 2 <= len(qs) <= 14 and not re.search(r'\d|歌曲|歌词|MV', qs, re.I) and qs.lower() in m_low:
                bonus += 8.0
                break
        # 歌词完整度：3~4 分钟歌正常约 25~65 句；过少说明缺词严重
        if dur and dur >= 100 and n_lines and n_lines < dur / 11.0:
            bonus -= 10.0
    except Exception:
        pass
    return bonus


# ---------------------------------------------------------------------------
# 逐句打轴（逐句 ASR 锚点对齐）：解决原曲 LRC 与 AI 翻唱/变速/节奏剪辑/前后裁切不匹配
# ---------------------------------------------------------------------------
_LW_ASR_LOCK = threading.Lock()
_LW_BG_LOCK = threading.Lock()
_LW_BG_RUNNING = set()
_LW_CACHE_VER = 3


def _lw_norm(s):
    # 折叠西/葡语重音后再去非字母数字，保证原词 canción 与 ASR cancion 能作为同一锚点匹配
    s_acc = _strip_accents(s or '').lower()
    # W69-S2：繁体原词统一转简体后再做逐字/二元组锚点比对（与简体 ASR 字符同一文字面；
    # 修复《千丝戏》等繁体歌词逐句打轴时二元组对不上 ASR 锚点 → 打不上轴/缺句）
    try:
        s_acc = _to_simp(s_acc)
    except Exception:
        pass
    return ''.join(ch for ch in s_acc if ch.isalnum())


def _lw_asr_cache_path(key):
    return os.path.join(LYRIC_DIR, _safe_key(key) + '.linewise_asr.json')


def _lw_chars_from_segments(segs):
    """把 [start, text, end] 识别分段展开成 [(ch, t_start, t_end)] 字符时间轴，滤除重复幻听长段。"""
    out = []
    for sg in segs or []:
        try:
            t0, txt, t1 = float(sg[0]), str(sg[1] or ''), float(sg[2] if len(sg) > 2 else sg[0] + 2.5)
        except Exception:
            continue
        t1 = max(t0 + 0.2, t1)
        chars = [ch.lower() for ch in txt if ch.isalnum()]
        try:
            _t2s_w = _s2t_maps()[1]
            if _t2s_w:
                chars = [_t2s_w.get(ch, ch) for ch in chars]
        except Exception:
            pass
        n = len(chars)
        if not n:
            continue
        # 幻听复读段过滤（如连续重复某个音节、长度离谱地长）
        dur_s = t1 - t0
        top_freq = max(chars.count(ch) for ch in set(chars)) / max(1, n)
        if (n > 45 and dur_s > 8 and top_freq > 0.45) or (dur_s > 0.35 and n / dur_s > 11.0):
            continue
        step = dur_s / max(1, n)
        for k, ch in enumerate(chars):
            cs = t0 + k * step
            ce = min(t1, cs + step)
            out.append((ch, cs, max(cs + 0.03, ce)))
    return out


def _lw_read_cached_chars(key, dur):
    # 优先读取逐句专用 char 时间戳缓存（full 模式产物）
    p = _lw_asr_cache_path(key)
    try:
        if os.path.isfile(p) and time.time() - os.path.getmtime(p) < 7 * 86400:
            with open(p, 'r', encoding='utf-8') as f:
                d = json.load(f)
            cov = float(d.get('covered_sec') or 0)
            chs = d.get('chars') or []
            if (d.get('ok') and cov >= min(dur or 0, 450.0) * 0.82 and len(chs) >= 30
                    and _asr_sig_compatible(d.get('model_sig'), allow_missing=True, d=d)):
                out = []
                try:
                    _t2s_r = _s2t_maps()[1] or {}
                except Exception:
                    _t2s_r = {}
                for x in chs:
                    ch = str(x[0]).lower()
                    if ch.isalnum():
                        ch = _t2s_r.get(ch, ch)
                        out.append((ch, float(x[1]), float(x[2])))
                if len(out) >= 30:
                    return out
    except Exception:
        pass
    # 不使用无逐字时间戳的老段级 .asr.json 插值兜底（段级时间常被量化成整数秒块，会产生伪精确锚点）
    return []


def _lw_run_asr_subprocess(item, lock_wait=20):
    """运行 asr_anchor.py full 模式生成整曲逐字时间戳缓存（复用同一文件避免重复转写）。"""
    import sys as _sys
    key = item.get('key') or item.get('bvid') or ''
    if not key:
        return []
    dur = _it_dur(item) or 180.0
    max_sec = min(300.0, max(30.0, dur))
    out_path = _lw_asr_cache_path(key)
    if not _LW_ASR_LOCK.acquire(timeout=lock_wait):
        return []
    try:
        # 锁内再查一次缓存
        cached = _lw_read_cached_chars(key, dur)
        if cached and os.path.isfile(out_path):
            return cached
        if _local_asr_block_reason():
            return []
        src_path = None
        try:
            import cache_media as cm
            src_path = cm.local_audio_path(key)
        except Exception:
            src_path = None
        is_local = bool(src_path and os.path.isfile(src_path))
        if not is_local:
            try:
                pu = app.fetch_playurl(item, aq=30216)
                urls = (pu or {}).get('urls') or []
                src_path = urls[0] if urls else None
            except Exception:
                src_path = None
        if not src_path:
            return []
        cmd = _asr_anchor_cmd(out_path, src_path, int(max_sec), is_local, True, '')
        _lw_to = (min(135, max(90, int(max_sec) * 0.65 + 35)) if _asr_plan_uses_cuda()
                  else min(240, max(120, int(max_sec) * 1.2 + 40)))
        t_lw_enter = time.time()
        pr = None
        try:
            with _gpu_heavy_slot('逐句打轴识别 ' + str(item.get('title') or key)[:30], kind='asr'):
                proc_lw = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           env=_asr_child_env(), cwd=_asr_child_cwd(),
                                           creationflags=(0x08000000 if os.name == 'nt' else 0))
                try:
                    while proc_lw.poll() is None:
                        now_lw = time.time()
                        cancelled_lw = False
                        try:
                            import lyric_task_manager as _ltm
                            cancelled_lw = (_ltm.is_current_thread_cancelled(key)
                                            or _ltm.is_key_invalidated_since(key, t_lw_enter))
                        except Exception:
                            cancelled_lw = False
                        if cancelled_lw:
                            try:
                                proc_lw.kill()
                                proc_lw.wait(timeout=5)
                            except Exception:
                                pass
                            app.log('linewise asr killed by cancel key=%s' % key)
                            return []
                        if now_lw - t_lw_enter > _lw_to:
                            try:
                                proc_lw.kill()
                                proc_lw.wait(timeout=5)
                            except Exception:
                                pass
                            app.log('linewise asr timeout key=%s' % key)
                            return []
                        time.sleep(0.25)
                    so_b, se_b = proc_lw.communicate(timeout=5)
                    pr = type('LWP', (), {'returncode': proc_lw.returncode, 'stdout': so_b, 'stderr': se_b})()
                except Exception:
                    if proc_lw.poll() is None:
                        try:
                            proc_lw.kill()
                        except Exception:
                            pass
                    raise
        except Exception as e_lw:
            if isinstance(e_lw, subprocess.TimeoutExpired):
                app.log('linewise asr timeout key=%s' % key)
                return []
            raise
        if pr.returncode != 0:
            app.log('linewise asr rc=%s err=%s' % (pr.returncode, (pr.stderr or b'').decode('utf-8', 'replace')[-200:]))
        try:
            with open(out_path, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if d.get('ok'):
                # 标记实际覆盖时长与格式版本，供后续缓存复用判断
                chs = d.get('chars') or []
                d['covered_sec'] = max([float(x[2]) for x in chs if len(x) >= 3] or [0.0])
                d['lw_v'] = _LW_CACHE_VER
                d['model_sig'] = str(d.get('model_sig') or _asr_model_sig())
                with open(out_path, 'w', encoding='utf-8') as f:
                    json.dump(d, f, ensure_ascii=False)
                if d['covered_sec'] >= min(dur, 450.0) * 0.6:
                    return _lw_read_cached_chars(key, dur)
        except Exception as e:
            app.log('linewise asr cache read err:', repr(e)[:80])
        return []
    finally:
        _LW_ASR_LOCK.release()


def _lw_get_chars(item, allow_run=True, lock_wait=20):
    key = item.get('key') or item.get('bvid') or ''
    if not key:
        return []
    dur = _it_dur(item)
    chs = _lw_read_cached_chars(key, dur)
    if len(chs) >= 30:
        return chs
    if allow_run:
        return _lw_run_asr_subprocess(item, lock_wait=lock_wait)
    return []


def _lw_is_credit_line(txt):
    s = (txt or '').strip()
    return bool(re.match(r'^(?:作词|作曲|编曲|词曲|制作|制作人|混音|母带|吉他|贝斯|鼓|键盘|词|曲|Lyrics|Music|Composer|Arranger)\b|^[^：:\s]{1,10}\s*[:：]', s))


def _lw_is_title_header(txt, item):
    """过滤 LRC 自带的「歌名 - 歌手 / 歌手 - 歌名」元信息头行，不当唱词对齐。"""
    s = (txt or '').strip()
    if ' - ' not in s or len(s) > 30:
        return False
    left = s.split(' - ', 1)[0].strip()
    nl = _lw_norm(left)
    if len(nl) < 4:
        return False
    title_n = _lw_norm(str((item or {}).get('title') or ''))
    return nl in title_n


def _lw_pair_sim(l_text, s_chars, start_pos):
    """计算 LRC 行与从 start_pos 开始的 ASR 字符窗口的对齐相似度，返回 (score, 最佳起点, 结束位置)。"""
    from difflib import SequenceMatcher
    m = len(s_chars)
    n = len(l_text)
    best = (-1.0, start_pos, start_pos + n)
    # 在 start_pos 附近小范围微调起点
    lo = max(0, start_pos - 5)
    hi = min(m - 1, start_pos + 5)
    for p in range(lo, hi + 1):
        win = ''.join(s_chars[p:p + n + 4])
        sm = SequenceMatcher(None, l_text, win, autojunk=False)
        blocks = sm.get_matching_blocks()
        matched = sum(b.size for b in blocks)
        ratio = matched / max(1, n)
        seq_r = sm.ratio()
        sc = 0.68 * ratio + 0.32 * seq_r
        if sc > best[0]:
            # 最后一个匹配字符结束位置；行首时间取「对应本行前 2 字的首个匹配块」起点，防前句尾词带偏
            last_end = p + n
            onset_p = p
            for b in blocks:
                if b.size >= 2 and b.a <= 2:
                    onset_p = p + b.b
                    break
            for b in blocks:
                if b.size > 0 and b.a < n:
                    last_end = b.b + b.size
            best = (sc, onset_p, min(m, last_end))
    return best


def _lw_verify_local_line(lt, t0, chars, s_chars, dur, tol=3.0, thresh=0.46):
    """在 t0 ± tol 秒范围内验证人声是否真在唱这句 lt；命中返回真实行首时间，否则返回 None。"""
    import bisect as _bs
    c_st = [c[1] for c in chars]
    lo = _bs.bisect_left(c_st, max(0.0, t0 - tol))
    hi = _bs.bisect_right(c_st, min(dur, t0 + tol))
    if hi <= lo:
        return None
    step = max(1, (hi - lo) // 14)
    best_sim, best_t = -1.0, t0
    for p in range(lo, hi, step):
        sc, op, _ = _lw_pair_sim(lt, s_chars, p)
        if abs(op - p) > 30:
            continue
        if sc > best_sim:
            best_sim, best_t = sc, chars[op][1]
    if best_sim >= thresh and abs(best_t - t0) <= tol + 1.2:
        return best_t
    return None


def _lw_silent_gaps(chars, min_gap=10.5, dur=0.0):
    """W21-L：本曲逐字 ASR 时间轴中「内部」长静默空档列表 [(start_prev_end, next_start)]（单位秒）。纯函数。
    只收集中段空档：排除片头前奏（前段结束太早，首句可能被 ASR 漏听但确实在唱）与片尾空档。"""
    out = []
    if not chars or len(chars) < 2:
        return out
    try:
        d = float(dur or 0)
    except Exception:
        d = 0.0
    min_prev = max(8.0, d * 0.07) if d else 8.0
    prev_end = None
    for c in chars:
        try:
            cs, ce = float(c[1]), float(c[2])
        except Exception:
            continue
        if ce <= cs:
            ce = cs + 0.05
        if prev_end is not None and cs - prev_end >= float(min_gap):
            if prev_end >= min_prev and (not d or cs <= d - 4.0):
                out.append((prev_end, cs))
        if prev_end is None or ce > prev_end:
            prev_end = ce
    return out


def _lw_in_silent_gap(t, gaps):
    """W21-L：时间 t 是否落在某段内部长静默空档内（离两端各留 0.35s 保护边）。"""
    try:
        tt = float(t)
    except Exception:
        return False
    for a, b in (gaps or []):
        if a + 0.35 <= tt <= b - 0.35:
            return True
    return False


def _cached_asr_span_loose(key, dur=0.0):
    """W21-L：只读本曲 ASR 缓存推算有效人声跨度 (first, last)，仅剔除制作名单/占位/过短行，不做循环去重。
    用于重打轴候选排序与歌词覆盖体检（纯本地只读，不触发 ASR/联网）。"""
    if not key:
        return None
    key = str(key)
    for suf in ('.linewise_asr.json', '.local_asr.json', '.asr.json'):
        p = os.path.join(LYRIC_DIR, _safe_key(key) + suf)
        if not os.path.isfile(p):
            continue
        try:
            with open(p, 'r', encoding='utf-8') as f:
                d = json.load(f)
        except Exception:
            continue
        rows = []
        for x in (d.get('lines') or []):
            if isinstance(x, dict):
                t, txt, e = x.get('t', x.get('start')), x.get('text'), x.get('end')
            elif isinstance(x, (list, tuple)) and len(x) >= 2:
                t, txt = x[0], x[1]
                e = x[2] if len(x) >= 3 else None
            else:
                continue
            try:
                tt = float(t)
            except Exception:
                continue
            s = str(txt or '').strip()
            if not s:
                continue
            try:
                if _is_stock_asr_line(s) or _is_credit_line(s):
                    continue
            except Exception:
                pass
            sn = re.sub(r'[\s\W_]+', '', s).lower()
            if len(sn) < 2 or sn in ('bgm', 'music', 'theend', 'thankyou'):
                continue
            try:
                ee = float(e) if e is not None else tt + 2.0
            except Exception:
                ee = tt + 2.0
            if ee <= tt:
                ee = tt + 1.2
            rows.append((max(0.0, tt), ee))
        if len(rows) < 2:
            continue
        first = min(r[0] for r in rows)
        last = max(r[1] for r in rows)
        if dur and float(dur) > 0:
            first = min(first, float(dur))
            last = min(last, float(dur))
        if last - first >= 8.0:
            return (round(first, 2), round(last, 2))
    return None


def _align_lines_linewise(lines, item, dur, allow_run=True, lock_wait=20, allow_multi=True):
    """对原曲 LRC 逐句匹配真实人声 ASR 时间：局部人声验证 + 分段单调映射；单版覆盖不足时自动多源人声拼合。"""
    from difflib import SequenceMatcher
    info = {'applied': False, 'anchors': 0}
    if not lines or len(lines) < 6 or not dur:
        return None, '', info
    dur = float(dur)
    chars = _lw_get_chars(item, allow_run=allow_run, lock_wait=lock_wait)
    if len(chars) < 30:
        return None, '本机人声识别文本不足，暂未做逐句打轴', info
    s_chars = [c[0] for c in chars]
    m = len(chars)
    bg_idx = {}
    for j in range(m - 1):
        bg = s_chars[j] + s_chars[j + 1]
        if bg not in bg_idx:
            bg_idx[bg] = [j]
        elif len(bg_idx[bg]) < 140:
            bg_idx[bg].append(j)

    clean = _clean_credit_lines(lines) or [list(x) for x in lines if x and len(x) >= 2]
    # W17-L：翻唱/裁剪/剪辑版——按本曲真实人声从原词抽取实际唱到的对应句（原句原文 + 实测起音时间），
    # 未唱到的原句不再插值硬塞进时间轴。证据不足返回 None，走下方原整首映射逻辑（保底不丢句）。
    try:
        _sub_asr = []
        try:
            with open(_lw_asr_cache_path(item.get('key') or item.get('bvid') or ''), 'r', encoding='utf-8') as _sf:
                _sd = json.load(_sf)
            _sub_asr = _sd.get('lines') or []
        except Exception:
            _sub_asr = []
        if not _sub_asr:
            _sub_asr = [[t, x] for t, x in _asr_text_lines(item)]
        _sub_out, _sub_info = extract_sung_subset(clean, _sub_asr, dur, chars=chars, item=item)
        if _sub_out is not None and _sub_info.get('applied'):
            info = {'applied': True, 'anchors': int(_sub_info.get('kept') or 0), 'total_lines': len(clean),
                    'kept_lines': len(_sub_out), 'subset_extracted': True,
                    'subset_removed': int(_sub_info.get('removed') or 0),
                    'subset_total': int(_sub_info.get('total') or 0),
                    'explained_ratio': _sub_info.get('explained_ratio'),
                    'kept_uncertain': int(_sub_info.get('kept_uncertain') or 0),
                    'chars_rescued': int(_sub_info.get('chars_rescued') or 0)}
            note = ('翻唱/裁剪/剪辑版：按本曲真实人声从原词 %d 句中抽取实际唱到的 %d 句并逐句对齐'
                    '（未唱 %d 句已剔除；原词文字不改，时间取本曲实测起音）'
                    % (len(clean), len(_sub_out), int(_sub_info.get('removed') or 0)))
            return _sub_out, note, info
    except Exception as _e_sub:
        app.log('subset extract err:', repr(_e_sub)[:80])
    N = len(clean)
    cand_per_line = [[] for _ in range(N)]
    for i, ln in enumerate(clean):
        if _lw_is_credit_line(ln[1]) or _lw_is_title_header(ln[1], item):
            continue
        lt = _lw_norm(ln[1])
        if len(lt) < 3:
            continue
        n = len(lt)
        votes = {}
        k_cnt = min(6, max(2, n - 1))
        ks = sorted(set(int(round(k * (n - 2) / max(1, k_cnt - 1))) for k in range(k_cnt)))
        for k in ks:
            if k < 0 or k + 1 >= n:
                continue
            bg = lt[k:k + 2]
            for p in bg_idx.get(bg, ()):
                implied = p - k
                if -8 <= implied <= m:
                    bkt = int(round(implied / 4.0))
                    votes[bkt] = votes.get(bkt, 0.0) + 1.0
        top_bkts = sorted(votes.items(), key=lambda x: -x[1])[:7]
        lc = []
        for bkt, _v in top_bkts:
            sc, pb, _pe = _lw_pair_sim(lt, s_chars, max(0, bkt * 4))
            if sc < 0.50 or pb >= m:
                continue
            ta = chars[pb][1]
            lc.append((ta, sc))
        lc.sort(key=lambda x: -x[1])
        keep = []
        for ta, q in lc:
            if all(abs(ta - k[0]) > 2.5 for k in keep):
                keep.append((ta, q))
            if len(keep) >= 4:
                break
        cand_per_line[i] = keep

    # 单调递增 DP：加入跳行惩罚，避免跨过大量歌词强行链接两端锚点
    dp = [None] * N
    for i in range(N):
        if not cand_per_line[i]:
            continue
        tl_i = float(clean[i][0])
        states = []
        for ta, q in cand_per_line[i]:
            st_val, st_path = q + 0.1, [(i, tl_i, ta, q)]
            for j in range(i - 1, -1, -1):
                if dp[j] is None:
                    continue
                tl_j = float(clean[j][0])
                dt_l = tl_i - tl_j
                if dt_l < 0.3:
                    continue
                for taj, valj, pathj in dp[j]:
                    dt_a = ta - taj
                    if dt_a < 0.35:
                        continue
                    r = dt_a / dt_l
                    if r < 0.40 or r > 2.30:
                        continue
                    skip_pen = 0.08 * max(0, (i - j) - 1)
                    cv = valj + q + 0.12 - skip_pen
                    if cv > st_val:
                        st_val, st_path = cv, pathj + [(i, tl_i, ta, q)]
            states.append((ta, st_val, st_path))
        states.sort(key=lambda x: -x[1])
        dp[i] = states[:4]

    best_sum, chain = 0.0, None
    for states in dp:
        if states and states[0][1] > best_sum:
            best_sum, chain = states[0][1], states[0][2]
    if not chain or len(chain) < 4:
        if allow_multi:
            return _lw_try_multisrc_pool(lines, item, dur, chars, info, None, reason='链过短')
        return None, '未能找到足够的逐句人声锚点', info

    chain = chain
    refined = []
    for k in range(len(chain)):
        if 0 < k < len(chain) - 1:
            _i0, tl0, ta0, _ = chain[k - 1]
            _ic, tlc, tac, _ = chain[k]
            _i1, tl1, ta1, _ = chain[k + 1]
            if tl1 - tl0 > 2.0:
                pred_ta = ta0 + (tlc - tl0) * (ta1 - ta0) / (tl1 - tl0)
                if abs(tac - pred_ta) > max(6.0, (tl1 - tl0) * 0.45):
                    continue
        refined.append(chain[k])
    chain = refined if len(refined) >= 4 else chain

    mean_q = sum(c[3] for c in chain) / max(1, len(chain))
    anchors_map = [(x[1], x[2]) for x in chain]
    mapped = {}
    anchor_idx_set = set(x[0] for x in chain)

    # 首锚点之前的信用行/引子行（限制在首锚点前后合理偏移范围内）
    first_tl, first_ta = anchors_map[0]
    shift0 = first_ta - first_tl
    pre_idx = list(range(0, chain[0][0]))
    for pi, mi in enumerate(pre_idx):
        tl = float(clean[mi][0])
        t0 = tl + shift0
        hi_pre = max(0.5, first_ta - 0.25)
        if t0 < 0.0 or t0 > hi_pre:
            # 插值落不进区间时按顺序在 [max(0.2, hi_pre - 6*n), hi_pre] 内均匀排布
            lo_pre = max(0.2, hi_pre - 5.5 * len(pre_idx))
            t0 = lo_pre + (hi_pre - lo_pre) * (pi + 0.5) / float(max(1, len(pre_idx)))
        mapped[mi] = max(0.1, min(hi_pre, t0))

    # 相邻近锚点之间线性插值（跨大段不硬填）
    for k in range(len(chain) - 1):
        li1, tl1, ta1, _ = chain[k]
        li2, tl2, ta2, _ = chain[k + 1]
        mapped[li1] = ta1
        # 原词一句也不删：即使两锚点间隔较远/中间跨多句，也全部按 LRC 相对位置插值铺满
        for mi in range(li1 + 1, li2):
            tl = float(clean[mi][0])
            frac = (tl - tl1) / max(0.05, tl2 - tl1)
            if frac <= 0.0 or frac >= 1.0:
                frac = (mi - li1) / float(max(1, li2 - li1))
            mapped[mi] = ta1 + max(0.05, min(0.95, frac)) * (ta2 - ta1)

    last_li, last_tl, last_ta, _ = chain[-1]
    mapped[last_li] = last_ta
    rate = 1.0
    if len(chain) >= 2:
        l1, tl1, ta1, _ = chain[-2]
        if last_tl - tl1 > 0.3:
            rate = max(0.5, min(1.6, (last_ta - ta1) / (last_tl - tl1)))
    tail_idx = list(range(last_li + 1, N))
    hi_tail = max(last_ta + 3.0, dur - 0.35)
    lo_tail = min(hi_tail - 0.5, last_ta + 0.4)
    for ti, mi in enumerate(tail_idx):
        tl = float(clean[mi][0])
        t0 = last_ta + max(0.5, (tl - last_tl) * rate)
        if t0 >= hi_tail or t0 <= last_ta:
            t0 = lo_tail + (hi_tail - lo_tail) * (ti + 1) / float(len(tail_idx) + 1)
        mapped[mi] = min(hi_tail, max(lo_tail, t0))

    # 非锚点原词句：附近人声文字复核命中且时间接近则吸附；复核未命中（如日英混合歌英文行被日语 ASR 听成假名、
    # 快唱/伴奏盖人声漏识别）一律保留原句于插值/预测时间点，绝不因 ASR 漏识别而删用户原词！
    # W21-L：唯一例外——该插值句落在本曲 ASR 逐字时间轴的一段长静默空档内（前后各 >10s 完全无人声字符）且
    # 局部文字复核也失败时，判定为「短版/异版候选多出来的未唱句」不再硬塞进间奏（如短版副歌被插进纯间奏）。
    _silent_gap_cache = _lw_silent_gaps(chars, min_gap=10.5, dur=dur)
    _romance_guard = bool(_looks_romance_lang_text(' '.join(str(x[1] or '') for x in clean[:50] if isinstance(x, (list, tuple)) and len(x) >= 2)))
    pairs = []
    dropped = 0
    for mi in sorted(mapped.keys()):
        txt = clean[mi][1]
        if _lw_is_title_header(txt, item):
            continue
        lt = _lw_norm(txt)
        t0 = mapped[mi]
        if mi in anchor_idx_set or _lw_is_credit_line(txt) or len(lt) < 3:
            pairs.append((t0, mi, txt, True))
            continue
        tv = _lw_verify_local_line(lt, t0, chars, s_chars, dur, tol=2.2, thresh=0.42)
        if tv is not None and abs(tv - t0) <= 2.5:
            pairs.append((tv, mi, txt, False))
        elif _lw_in_silent_gap(t0, _silent_gap_cache) and not _romance_guard:
            dropped += 1
            info['dropped_silent'] = int(info.get('dropped_silent') or 0) + 1
        else:
            pairs.append((t0, mi, txt, False))
            info['kept_interp'] = int(info.get('kept_interp') or 0) + 1

    pairs.sort(key=lambda x: (x[0], x[1]))
    out_lines = []
    prev_t, prev_cred = -10.0, True
    for t, mi, txt, is_anc in pairs:
        is_c = _lw_is_credit_line(txt)
        # 不静默丢弃非锚点原词行：密唱西/葡语等快句只做最小间隔顺推，防止「大量缺句」
        min_gap = 0.22 if (is_c or prev_cred or _romance_guard) else max(0.28, min(0.65, 0.05 * len(_lw_norm(txt))))
        if prev_t > -5 and t < prev_t + min_gap:
            t = prev_t + min_gap
        if t > dur - 0.12 and out_lines:
            # 片尾挤压时保持严格递增且不丢文本
            t = min(dur - 0.05, prev_t + 0.15) if prev_t + 0.15 < dur else prev_t + 0.02
        t = max(0.0, t)
        out_lines.append([round(t, 2), txt])
        prev_t = t
        prev_cred = is_c

    asr_first_t = chars[0][1]
    asr_last_t = chars[-1][2]
    vocal_span = max(20.0, asr_last_t - asr_first_t)
    span_cov = 0.0
    if out_lines:
        non_c_times = [x[0] for x in out_lines if not _lw_is_credit_line(x[1])]
        if non_c_times:
            span_cov = max(0.0, non_c_times[-1] - non_c_times[0]) / vocal_span
    info.update({'anchors': len(chain), 'total_lines': N, 'kept_lines': len(out_lines), 'mean_sim': round(mean_q, 3), 'span_cov': round(span_cov, 3), 'dropped': dropped})
    # 若逐句对齐在强锚点下保留了人声确认的局部子集，或剔除了落在实测长静默段内的原词句，显式标记 subset 属性供下游按抽句评估
    if (len(clean) >= 8 and len(out_lines) <= 0.72 * len(clean) and len(chain) >= 4) or (
            int(info.get('dropped_silent') or 0) >= 2 and len(out_lines) <= 0.85 * len(clean) and len(chain) >= 3):
        info['subset_extracted'] = True

    # 单版 LRC 覆盖不到整曲人声（典型：混编拼接/大段删减/多曲拼盘单曲）→ 自动多源原词按人声逐句拼合
    if allow_multi and (span_cov < 0.72 or len(out_lines) < max(8, int(len(lines) * 0.30))):
        pooled = _lw_try_multisrc_pool(lines, item, dur, chars, info, (out_lines, span_cov), reason='单版覆盖不足')
        if pooled[0] is not None:
            return pooled
    if len(out_lines) < 6:
        return None, '逐句映射结果行数不足', info

    shifts = [abs(out_lines[k][0] - float(clean[min(k, len(clean) - 1)][0])) for k in range(len(out_lines))]
    shifts_sorted = sorted(shifts)
    med_shift = shifts_sorted[len(shifts) // 2] if shifts_sorted else 0.0
    info['median_shift'] = round(med_shift, 2)
    info['applied'] = True
    note = ('已用原曲歌词逐句打轴：按本曲真实人声对齐 %d 句锚点并逐句校验（局部节奏/变速差异已分段校准，偏移中位数 %.1fs）'
            % (len(chain), med_shift))
    return out_lines, note, info


def _lw_upstream_enabled():
    """[recall-upstream] 上游多候选总开关：BM_RECALL_UPSTREAM=0/false/off/no 回退旧行为（Top3、单候选）。"""
    try:
        return str(os.environ.get('BM_RECALL_UPSTREAM', '1')).strip().lower() not in ('0', 'false', 'off', 'no')
    except Exception:
        return True


def _lw_fetch_k(default_k=10, hard_cap=10):
    """[recall-upstream] 上游原词候选保留上限：BM_LRC_FETCH_K 优先，否则复用 BM_RECALL_POOL_K，默认 10（夹取 1~10）。
    BM_RECALL_UPSTREAM=0 时回退旧值 3；夹取上限防候选无限放大。"""
    try:
        if not _lw_upstream_enabled():
            return 3
        raw = str(os.environ.get('BM_LRC_FETCH_K', '') or '').strip()
        if not raw:
            raw = str(os.environ.get('BM_RECALL_POOL_K', '') or '').strip()
        k = int(raw) if raw else int(default_k)
        return max(1, min(int(hard_cap), k))
    except Exception:
        return int(default_k)


def _amll_fill_enabled():
    """[amll-fill] AMLL 补位来源开关：仅 BM_AMLL=1 时启用（默认 0）。"""
    try:
        return str(os.environ.get('BM_AMLL', '0')).strip().lower() in ('1', 'true', 'on', 'yes')
    except Exception:
        return False


def _amll_fill_candidates(item, queries, dur, primaries, t_multi0=None):
    """[amll-fill] BM_AMLL=1 且原源没有带时间轴有效候选时，用 AMLL 公开库补 0~1 个候选；失败静默返回 None。
    只做补位：source='amll' 不在 _LRC_CORE_PIDS、不参与同源互证；单次最多 2 请求、每请求 <=2.5s，且整体耗时受限。"""
    try:
        if not _amll_fill_enabled():
            return None
        if t_multi0 is not None and (time.time() - float(t_multi0)) > 6.0:
            return None
        for r in (primaries or []):
            try:
                if r.get('lines') and r.get('has_time', True) is not False and len(r['lines']) >= 4:
                    return None
            except Exception:
                continue
        try:
            import lyric_amll as _amll
        except Exception:
            return None
        got = _amll.amll_fill(item, queries=queries, duration=dur)
        if not isinstance(got, dict) or not got.get('lines') or len(got['lines']) < 4:
            return None
        r = dict(got)
        r['source'] = 'amll'
        r['amll_fill'] = True
        return r
    except Exception:
        return None


def _lw_fetch_lrc_multi(item, q=''):
    """并发拉曲库 LRC 候选并返回与原曲核心标题相关的候选（旧为前 3 个不同版本；BM_RECALL_UPSTREAM 开启时保留 Top K，
    同源备选来自本次已取回并校验过的 _lw_alts，零新增网络请求；不覆盖主缓存）。"""
    from concurrent.futures import ThreadPoolExecutor
    t_multi0 = time.time()
    queries = _queries_for(item, q)
    dur = _it_dur(item)
    core = (queries[0] if queries else str(item.get('title') or '')).strip()
    multi_on = _lw_upstream_enabled()
    fetch_k = _lw_fetch_k()

    def _one(pid):
        try:
            _nm, fn = PROVIDER_MAP.get(pid, (None, None))
            if not fn:
                return None
            if multi_on and fetch_k > 1 and pid in ('netease', 'kugou', 'kuwo', 'lrclib'):
                # 仅这 4 个曲库函数支持 want_alts（零新增网络：复用其本次已取回并校验过的备选）；咪咕不额外拉取
                try:
                    r = fn(item, queries, want_alts=True)
                except TypeError:
                    r = fn(item, queries)
            else:
                r = fn(item, queries)
            if r and r.get('ok') and r.get('lines'):
                r = dict(r)
                r['source'] = pid
                return r
        except Exception:
            pass
        return None

    ex = ThreadPoolExecutor(max_workers=4)
    try:
        futs = [ex.submit(_one, pid) for pid in _LW_ORIG_LRC_PIDS]
        results = []
        for f in futs:
            try:
                results.append(f.result(timeout=18))
            except Exception:
                results.append(None)
    finally:
        ex.shutdown(wait=False)

    # 过滤与核心歌名无关的标签跑偏候选（如「使命召唤」标签搜来的《使命之战》）
    def _rel(r):
        mt = str(r.get('match') or r.get('title') or '')
        if r.get('name_ns') is not None and float(r.get('name_ns')) >= 36.0:
            return True
        mc, sc0 = _lw_norm(mt), _lw_norm(core)
        if len(sc0) >= 4 and sc0[:4] in mc:
            return True
        # 取英文/数字词或连续 3+ 汉字词检查重合
        import re as _re
        toks = _re.findall(r'[a-zA-Z]{4,}|[\u4e00-\u9fff]{3,}', core)
        return any(t.lower() in mc.lower() for t in toks[:4])

    def _okey(r):
        return -(float(r.get('score') or 40.0) + (float(r.get('name_ns') or 40.0) * 0.4)
                 + _lrc_orig_rank_bonus(r, item, queries, len(r.get('lines') or []), dur))

    cands = [r for r in results if r and _rel(r)]
    cands.sort(key=_okey)
    # [recall-upstream] 弹出同源备选（任何模式下都不把内部字段 _lw_alts 泄露给下游）
    primaries = []
    alts = []
    for r in cands:
        try:
            _alt_raw = r.pop('_lw_alts', None) if isinstance(r, dict) else None
        except Exception:
            _alt_raw = None
        primaries.append(r)
        if multi_on and fetch_k > 3 and _alt_raw:
            try:
                for _x in list(_alt_raw)[:3]:
                    if not isinstance(_x, dict) or not _x.get('lines'):
                        continue
                    _x = dict(_x)
                    _src = str(r.get('source') or _x.get('source') or '')
                    _x['source'] = _src
                    _x['alt_of'] = _src
                    alts.append(_x)
            except Exception:
                pass
    # [amll-fill] BM_AMLL=1 时才启用：仅当原源没有带时间轴有效候选时补位（默认 0 不产生任何新网络请求）
    try:
        amll_fill = _amll_fill_candidates(item, queries, dur, primaries, t_multi0)
    except Exception:
        amll_fill = None
    if (not multi_on) or fetch_k <= 3:
        # BM_RECALL_UPSTREAM=0 或 K<=3：完全保持旧返回（旧 [:3]，K 显式<=3 时按 K）
        _base = primaries[:3] if not multi_on else primaries[:max(1, fetch_k)]
        return (_base + [amll_fill]) if amll_fill else _base
    if not alts:
        _base = primaries[:fetch_k]
        return (_base + [amll_fill]) if amll_fill else _base
    try:
        old_n = min(3, len(primaries))
        seen = set()
        for p in primaries:
            try:
                _t = '|'.join(str(x[1]) for x in (p.get('lines') or []))
                seen.add(_lw_norm(_t)[:160])
            except Exception:
                continue
        scored = []
        for p in primaries[old_n:]:
            scored.append((p, -_okey(p)))
        for a in alts:
            try:
                if not _rel(a):
                    continue
                _t2 = '|'.join(str(x[1]) for x in (a.get('lines') or []))
                _k2 = _lw_norm(_t2)[:160]
                if not _k2 or _k2 in seen:
                    continue
                seen.add(_k2)
                scored.append((a, -_okey(a)))
            except Exception:
                continue
        scored.sort(key=lambda x: -x[1])
        out = list(primaries[:old_n]) + [x[0] for x in scored]
        out = out[:fetch_k]
        try:
            if len(out) > 3:
                app.log('[recall-upstream] lw_fetch_lrc_multi pool=%d prim=%d alt=%d k=%d'
                        % (len(out), len(primaries), len(alts), fetch_k))
        except Exception:
            pass
        return (out + [amll_fill]) if amll_fill else out
    except Exception:
        try:
            return (primaries[:3] + [amll_fill]) if amll_fill else primaries[:3]
        except Exception:
            return primaries[:3]


def _lw_try_multisrc_pool(primary_lines, item, dur, chars, base_info, cur_res, reason=''):
    """多版原曲 LRC 各自在本曲真实人声里逐句寻址，合并去重并按时间排序（专治混编拼接/多版本剪辑单曲）。"""
    from difflib import SequenceMatcher
    dur = float(dur)
    extra_lrcs = []
    try:
        multi = _lw_fetch_lrc_multi(item)
        for r in multi:
            ls = r.get('lines') or []
            if ls and ls != primary_lines:
                extra_lrcs.append(ls)
            if len(extra_lrcs) >= 2:
                break
    except Exception:
        extra_lrcs = []

    # 如果额外版本也没有，只是单版剪词，不硬拼
    lrc_lists = [primary_lines] + extra_lrcs
    s_chars = [c[0] for c in chars]
    m = len(chars)
    bg_idx = {}
    for j in range(m - 1):
        bg = s_chars[j] + s_chars[j + 1]
        if bg not in bg_idx:
            bg_idx[bg] = [j]
        elif len(bg_idx[bg]) < 140:
            bg_idx[bg].append(j)

    pool = []
    for lrc_lines in lrc_lists:
        for ln in (lrc_lines or []):
            txt = ln[1]
            if _lw_is_credit_line(txt) or _lw_is_title_header(txt, item):
                continue
            lt = _lw_norm(txt)
            if len(lt) < 4:
                continue
            n = len(lt)
            votes = {}
            k_cnt = min(8, max(3, n - 1))
            ks = sorted(set(int(round(k * (n - 2) / max(1, k_cnt - 1))) for k in range(k_cnt)))
            for k in ks:
                if k < 0 or k + 1 >= n:
                    continue
                for p in bg_idx.get(lt[k:k + 2], ()):
                    imp = p - k
                    if -8 <= imp <= m:
                        bkt = int(round(imp / 4.0))
                        votes[bkt] = votes.get(bkt, 0.0) + 1.0
            top_bkts = sorted(votes.items(), key=lambda x: -x[1])[:14]
            for bkt, _ in top_bkts:
                sc, op, pe = _lw_pair_sim(lt, s_chars, max(0, bkt * 4))
                if sc < 0.55 or op >= m:
                    continue
                ta = chars[op][1]
                pe_c = min(m - 1, max(op, pe - 1))
                te = chars[pe_c][2]
                span = max(0.5, min(6.0, te - ta))
                if te - ta > n * 0.55 + 3.0:
                    continue
                pool.append((ta, ta + span, sc, lt, txt))

    if len(pool) < 8:
        return (cur_res[0], '已用原曲歌词逐句打轴（部分片段按真实人声校准）', dict(base_info, applied=True)) if cur_res else (None, '人声候选不足', base_info)

    pool.sort(key=lambda x: -x[2])
    accepted = []
    used_pool = set()

    def _fits_gap_or_list(ta, te, lt, limit_list):
        for ata, ate, alt, _t, _q in limit_list:
            if abs(ta - ata) < 2.2:
                if SequenceMatcher(None, lt, alt).ratio() >= 0.45 or abs(ta - ata) < 0.85:
                    return False
            ov = min(te, ate) - max(ta, ata)
            if ov > 0.45 * min(te - ta, ate - ata):
                return False
        return True

    for idx, (ta, te, q, lt, txt) in enumerate(pool):
        if _fits_gap_or_list(ta, te, lt, accepted):
            accepted.append((ta, te, lt, txt, q))
            used_pool.add(idx)

    accepted.sort(key=lambda x: x[0])
    # 大空档补句：相邻已选句间隔 >6.5s 时，从池里挑能完整放进空档的真实人声匹配补入
    for _pass in range(2):
        additions = []
        for k in range(len(accepted) - 1):
            ata, ate = accepted[k][0], accepted[k][1]
            bta = accepted[k + 1][0]
            if bta - ate < 6.5:
                continue
            gap_cands = []
            for idx, p in enumerate(pool):
                if idx in used_pool:
                    continue
                if p[0] >= ate + 0.4 and p[1] <= bta - 0.3:
                    gap_cands.append((idx, p))
            gap_cands.sort(key=lambda ip: -ip[1][2])
            for idx, p in gap_cands:
                cur_all = accepted + additions
                if _fits_gap_or_list(p[0], p[1], p[3], cur_all):
                    additions.append(p)
                    used_pool.add(idx)
                    break
        if not additions:
            break
        accepted = sorted(accepted + additions, key=lambda x: x[0])

    accepted.sort(key=lambda x: x[0])
    out = []
    prev_t = -1.0
    for ta, te, lt, txt, q in accepted:
        t = round(max(0.0, ta), 2)
        if prev_t >= 0 and t < prev_t + 0.55:
            t = round(prev_t + 0.6, 2)
        if t >= dur - 0.2:
            continue
        out.append([t, txt])
        prev_t = t

    if len(out) < 6:
        if cur_res and cur_res[0]:
            return cur_res[0], '已用原曲歌词逐句打轴（按本曲人声分段校准）', dict(base_info, applied=True)
        return None, '人声拼合有效行数不足', base_info

    # 与单版结果比较覆盖度：只有拼合版确实覆盖更多人声区间时才替换单版结果
    if cur_res and cur_res[0] and len(cur_res[0]) >= 6:
        old_span = (cur_res[0][-1][0] - cur_res[0][0][0])
        new_span = (out[-1][0] - out[0][0])
        if old_span > new_span * 1.15 and len(cur_res[0]) >= len(out):
            info = dict(base_info, applied=True)
            info['linewise_merged'] = False
            return cur_res[0], '已用原曲歌词逐句打轴（按本曲人声逐句校验）', info

    asr_first_t = chars[0][1]
    asr_last_t = chars[-1][2]
    span_cov = (out[-1][0] - out[0][0]) / max(20.0, asr_last_t - asr_first_t)
    info = dict(base_info)
    info.update({'applied': True, 'linewise_merged': True, 'kept_lines': len(out), 'span_cov': round(span_cov, 3), 'lrc_versions_used': 1 + len(extra_lrcs)})
    note = '检测到混编/多版剪辑，已用原曲多版歌词按本曲人声逐句拼合对轴（%d 句均匹配到真实人声，覆盖至 %.0fs）' % (len(out), out[-1][0])
    return out, note, info


_LW_ORIG_LRC_PIDS = ('netease', 'kugou', 'kuwo', 'migu', 'lrclib')


def _lw_fetch_orig_lrc(item, q=''):
    """并发请求曲库 LRC 源拿原曲歌词（不覆盖主歌词缓存），按原曲相关度挑最好的候选。"""
    from concurrent.futures import ThreadPoolExecutor
    queries = _queries_for(item, q)
    dur = _it_dur(item)

    def _one(pid):
        try:
            _nm, fn = PROVIDER_MAP.get(pid, (None, None))
            if not fn:
                return None
            r = fn(item, queries)
            if not r or not r.get('ok') or not r.get('lines'):
                return None
            r = dict(r)
            r['source'] = pid
            return r
        except Exception:
            return None

    best = None
    best_rank = -1e9
    ex = ThreadPoolExecutor(max_workers=4)
    try:
        futs = [ex.submit(_one, pid) for pid in _LW_ORIG_LRC_PIDS]
        results = []
        for f in futs:
            try:
                results.append(f.result(timeout=18))
            except Exception:
                results.append(None)
    finally:
        ex.shutdown(wait=False)
    for r in results:
            if not r:
                continue
            n_lines = len(r.get('lines') or [])
            sc = float(r.get('score') or 40.0) + _lrc_orig_rank_bonus(r, item, queries, n_lines, dur)
            if sc > best_rank:
                best_rank = sc
                best = r
    return best


def _linewise_align_current_core(item, q=''):
    """前端「逐句打轴」按钮入口：优先取原曲 LRC 歌词，按本曲人声逐句打轴并写缓存。"""
    if _local_asr_block_reason():
        return _fallback_align_without_asr(item, mode='linewise', src='auto', q=q)
    key = item.get('key') or item.get('bvid') or ''
    dur = _it_dur(item)
    cur = None
    if not q:
        cur = _read_cache(key)
    # 若当前缓存是平台字幕/B站AI轨/本机识别字幕，或需要强制拿干净原曲歌词，则并发取曲库原曲 LRC
    if (not cur or not cur.get('ok') or not cur.get('lines') or cur.get('source') not in _LW_ORIG_LRC_PIDS):
        orig = _lw_fetch_orig_lrc(item, q=q)
        if orig and orig.get('lines'):
            orig = dict(orig)
            orig['key'] = key
            orig['lyric_ver'] = LYRIC_CACHE_VER
            cur = orig
    if (not cur or not cur.get('ok') or not cur.get('lines')):
        cur = get_lyrics(item, src='auto', q=q, force=False)
    if not cur or not cur.get('lines'):
        return {'ok': False, 'error': '当前还没有可用歌词，请先匹配到原曲歌词再逐句打轴'}
    cur = dict(cur)
    if cur.get('source') == 'instrumental':
        return dict(cur, align_note='纯音乐曲目无需逐句打轴')
    nl, note, info = _align_lines_linewise(cur['lines'], item, dur, allow_run=True, lock_wait=105)
    if not nl:
        # 逐句锚点不足时退回原自动对轴（整体偏移），保证用户至少有改善
        alt, off, alt_note, ok_alt = unified_lyric_align(cur['lines'], item, dur, aggressive=False)
        if alt:
            cur['lines'] = alt
            cur['auto_offset'] = off
            cur['align_note'] = (note + '；已退回整体偏移对轴：' + (alt_note or ''))
            cur['linewise_aligned'] = False
        else:
            return dict(cur, ok=False, error=note or '逐句打轴未成功')
    else:
        cur['lines'] = nl
        cur['linewise_aligned'] = True
        cur['linewise_info'] = info
        cur['linewise_ts'] = time.time()
        cur['align_note'] = note
    cur['manual_aligned'] = True
    cur['lyric_ver'] = LYRIC_CACHE_VER
    cur['key'] = key
    cur['time_ok'] = True if _validate_lines(cur['lines'], dur, True)[0] else cur.get('time_ok', True)
    cur.update(_lines_time_info(cur, dur))
    _attach_phonetics(cur)
    try:
        _write_cache(key, dict(cur, cached=False))
    except Exception:
        pass
    cur['cached'] = False
    cur['ok'] = True
    return cur


def _lw_kick_background(item, key, src_id, took_val):
    """无识别缓存时后台跑逐句打轴并写回缓存（不影响首屏秒出歌词）。"""
    try:
        import lyric_task_manager as _ltm_k
        if _ltm_k.forbid_local_asr() or not _ltm_k.local_auto_enabled():
            return False
    except Exception:
        pass
    # 档案去重：同一视频自动逐句打轴只跑一次，已有档案直接复用；人工点击打轴接口不受限
    try:
        import lyric_archive as _arc_lw
        if _arc_lw.should_skip_auto(key, _arc_lw.OP_LYRIC_ALIGN, item):
            return False
    except Exception:
        pass
    with _LW_BG_LOCK:
        if key in _LW_BG_RUNNING:
            return False
        _LW_BG_RUNNING.add(key)

    def _record_lw(res):
        try:
            import lyric_archive as _arc_lw2
            _arc_lw2.record_result(key, _arc_lw2.OP_LYRIC_ALIGN, res, item=item, source='auto', manual=False)
        except Exception:
            pass

    job_gen = None
    try:
        import lyric_task_manager as _ltm
        job_gen = _ltm.get_gen(key)
    except Exception:
        pass
    t_job_start = time.time()

    def _job():
        try:
            dur = _it_dur(item)
            chs = _lw_run_asr_subprocess(item)
            if len(chs) < 30:
                _record_lw({'ok': False, 'error': '本机人声识别不可用或人声时间戳不足，自动逐句打轴未执行'})
                return
            if job_gen is not None:
                try:
                    import lyric_task_manager as _ltm2
                    if _ltm2.get_gen(key) != job_gen or _ltm2.is_key_invalidated_since(key, t_job_start):
                        return
                except Exception:
                    pass
            cur = _read_cache(key)
            if not cur or not cur.get('ok') or not cur.get('lines'):
                return
            # 只在用户没手动换过歌词时覆盖（用户固化/手动校对缓存绝不覆盖）
            if cur.get('confirmed_by_user') or cur.get('manual_aligned'):
                return
            if cur.get('source') != src_id or cur.get('linewise_aligned') or abs(float(cur.get('took') or -1) - float(took_val)) > 0.001:
                return
            # 用刚生成的 char 缓存直接跑对齐（避免再触发子进程）
            nl, note, info = _align_lines_linewise(cur['lines'], item, dur, allow_run=False)
            if nl:
                out = dict(cur)
                out['lines'] = nl
                out['linewise_aligned'] = True
                out['linewise_pending'] = False
                out['linewise_info'] = info
                out['linewise_ts'] = time.time()
                out['align_note'] = note
                try:
                    import smart_lyric as _sm_lwbg
                    if _sm_lwbg.is_live_like(item, str(out.get('match') or '')):
                        out['live_detected'] = True
                        out['live_reanchored'] = True
                except Exception:
                    pass
                out.update(_lines_time_info(out, dur))
                _attach_phonetics(out)
                _write_cache(key, out, expected_gen=job_gen)
                _record_lw(dict(out, ok=True))
        except Exception as e:
            app.log('linewise bg err:', repr(e)[:100])
            _record_lw({'ok': False, 'error': '自动逐句打轴异常：%s' % str(e)[:80]})
        finally:
            with _LW_BG_LOCK:
                _LW_BG_RUNNING.discard(key)

    threading.Thread(target=_job, daemon=True, name='linewise-bg').start()
    return True


def unified_lyric_align(lines, item, dur, aggressive=False):
    """统一自动对轴：人声识别文本投票偏移（最准） -> 稳定包络偏移 -> （时长不匹配才做）窗口拟合。
    返回 (new_lines_or_None, applied_offset, note, ok_valid)"""
    if not lines or len(lines) < 4 or not dur:
        return lines, 0.0, '', False
    lines = _clean_credit_lines(lines)
    ok_before, _ = _validate_lines(lines, dur, True)
    if not _is_instrumental_like(item):
        try:
            nl_w, note_w, info_w = _align_lines_linewise(lines, item, dur, allow_run=bool(aggressive))
            if nl_w is not None and info_w.get('applied'):
                return nl_w, float(info_w.get('median_shift') or 0.0), note_w, True
        except Exception as e:
            app.log('linewise in unified align err:', repr(e)[:100])
    try:
        anchor = _anchor_asr_lines(item)
    except Exception as e:
        app.log('anchor lines err:', repr(e)[:80])
        anchor = []
    if len(anchor) >= 4:
        delta, inl, avg_sim = _text_vote_offset(lines, anchor)
        need_in = max(4, min(10, int(len(anchor) * 0.2)))
        if delta is not None and inl >= need_in and avg_sim >= 0.28:
            if abs(delta) >= 0.25:
                cand = _clean_shift_lines(lines, delta, dur)
                ok_c, _ = _validate_lines(cand, dur, True)
                if ok_c or (karaoke_relaxed_ok(cand, dur) and _is_karaoke_bgm(item)):
                    return cand, delta, ('已按真实人声识别自动对轴 %+0.1fs（核对 %d 句）' % (delta, inl)), True
            return lines, 0.0, ('已按真实人声核对：当前歌词时间轴吻合（无需偏移）' if ok_before else ''), ok_before
    pack = _audio_flux(item)
    if not pack:
        return lines, 0.0, ('未取到音频/人声对齐特征，保持原时间轴' if aggressive else ''), ok_before
    span_max = 60.0 if not ok_before else (20.0 if aggressive else 16.0)
    best_s, best_sc, ref_sc = _best_shift_stable(lines, pack, dur, span_max=span_max)
    gain = best_sc / max(1e-6, ref_sc)
    min_abs = 0.45 if not ok_before else 0.8
    min_gain = 1.15 if not ok_before else 1.28
    if abs(best_s) >= min_abs and gain >= min_gain:
        cand = _clean_shift_lines(lines, best_s, dur)
        ok_a, _ = _validate_lines(cand, dur, True)
        if ok_a:
            return cand, best_s, ('已按音频起音包络自动对轴 %+0.1fs' % best_s), True
    if not ok_before:
        seg_lines, seg_delta, _rel = _fit_segment_lines(lines, dur, pack)
        if seg_lines is not None:
            return seg_lines, seg_delta, ('已识别为截短/片段版本：已按音频窗口裁剪适配 %+0.1fs' % seg_delta), True
        # 首尾跨度兜底贴边
        f0, l0 = lines[0][0], lines[-1][0]
        if l0 > dur * 1.12 and (l0 - f0) <= dur * 1.15:
            d2 = (dur * 0.90) - l0
            cand2 = _clean_shift_lines(lines, d2, dur)
            ok2, _ = _validate_lines(cand2, dur, True)
            if ok2 and abs(d2) >= 0.5:
                return cand2, round(d2, 2), ('已按曲目时长范围校正时间轴 %+0.1fs' % d2), True
    return lines, 0.0, ('音频特征未显示显著偏移，保持当前时间轴' if aggressive else ''), ok_before


def karaoke_relaxed_ok(lines, dur):
    """伴奏 BGM 宽松时间轴判定：大部分行落在曲目内且末行接近曲目即可用于跟唱。"""
    if not lines or len(lines) < 4 or not dur or dur <= 30:
        return False
    ts = [float(x[0]) for x in lines]
    inside = sum(1 for t in ts if -2.0 <= t <= dur + 2.0) / max(1, len(ts))
    return inside >= 0.65 and ts[0] <= min(120.0, dur * 0.45) and 0.35 * dur <= max(ts) <= dur * 1.35


def src_ok_name(res):
    nns = (res or {}).get('name_ns')
    if nns is None:
        return float((res or {}).get('score') or 0) >= 48.0
    return float(nns or 0) >= 30.0


def manual_audio_align(lines, item, dur, force=False):
    """手动选源/选候选时的自动对轴：返回 (lines, applied_off, note, ok_flag)"""
    nl, off, note, ok = unified_lyric_align(lines, item, dur, aggressive=bool(force))
    return nl, off, note, ok


def _align_current_lyric_core(item, src='auto', q=''):
    """「立即自动对轴」：对当前缓存/指定源歌词做人声锚点+包络自动对轴并写缓存。

    重锚判定（wave9-D）：
    - 只有取得真实对齐证据（逐句人声打轴 / 人声文本投票核对吻合 / 包络或拟合产生实际时间变化）才标记 manual_aligned 锁定缓存；
    - 现场/改编版（标题或当前 match 含 Live/现场等）必须取得逐句人声重锚证据；仅整体平移/包络偏移或保持原时间轴不算重锚，
      标记 timeline_suspect / retime_unanchored，绝不把原版录音室时间轴锁成手动校对。
    """
    key = item.get('key') or item.get('bvid') or ''
    dur = _it_dur(item)
    cur = None
    if not q:
        cur = _read_cache(key)
    if not cur or not cur.get('ok') or not cur.get('lines'):
        cur = get_lyrics(item, src=src or 'auto', q=q, force=False)
    if not cur or not cur.get('lines'):
        return cur or {'ok': False, 'error': '当前没有可对轴的歌词'}
    cur = dict(cur)
    if cur.get('source') == 'instrumental':
        return dict(cur, align_note='纯音乐字幕无需自动对轴')
    chosen, off, note, ok_c = unified_lyric_align(cur['lines'], item, dur, aggressive=True)
    _type_live = False
    try:
        import smart_lyric as _sm_live
        _type_live = bool(_sm_live.is_live_like(item, str(cur.get('match') or '') + ' ' + str(cur.get('title') or '')))
    except Exception:
        _type_live = bool(re.search(r'(?i)(?<![A-Za-z])live(?![A-Za-z])|现场|演唱会|巡演|unplugged|不插电', str(item.get('title') or '') + ' ' + str(cur.get('match') or '')))
    _note_s = str(note or '')
    _linewise_ev = ('逐句打轴' in _note_s) or ('逐句人声' in _note_s) or bool(cur.get('linewise_aligned') and _note_s and '保持当前' not in _note_s)
    _text_ev = ('真实人声核对' in _note_s) or ('真实人声识别自动对轴' in _note_s)
    _moved = False
    if chosen is not None and isinstance(cur.get('lines'), list) and len(chosen) == len(cur['lines']):
        try:
            _moved = any(abs(float(a[0]) - float(b[0])) > 0.2 for a, b in zip(chosen, cur['lines']))
        except Exception:
            _moved = True
    _has_evidence = bool(_linewise_ev or _text_ev or (_moved and off not in (0, 0.0, None)))
    if _type_live:
        # 现场版：整体平移/包络平移不保留录音室相对时间 → 只认逐句人声证据
        _has_evidence = bool(_linewise_ev or _text_ev)
    if chosen is not None:
        cur['lines'] = chosen
        cur['auto_offset'] = off
        cur['align_note'] = _note_s or ('已自动对轴 %+0.1fs' % off)
        cur['lyric_ver'] = LYRIC_CACHE_VER
        cur['key'] = key
        if _has_evidence:
            cur['manual_aligned'] = True
            cur['time_ok'] = True if _validate_lines(chosen, dur, True)[0] else cur.get('time_ok', True)
            cur.pop('timeline_suspect', None)
            cur.pop('retime_unanchored', None)
            if _type_live:
                cur['live_detected'] = True
                cur['live_reanchored'] = bool(_linewise_ev or _text_ev)
        else:
            cur['manual_aligned'] = bool(cur.get('manual_aligned') and not _type_live)
            cur['auto_align_unanchored'] = True
            cur['time_ok'] = False if _type_live else cur.get('time_ok', True)
            cur['timeline_suspect'] = True
            cur['retime_unanchored'] = True
            if _type_live:
                cur['live_detected'] = True
                cur['live_reanchored'] = False
            cur['align_note'] = (_note_s + '；' + ('现场/改编版未取得逐句人声锚点，未按原版时间轴锁定' if _type_live else '未取得真实对齐证据，保持原时间轴（未锁定为手动校对）')).strip('；')
        cur.update(_lines_time_info(cur, dur))
        _attach_phonetics(cur)
        try:
            _write_cache(key, dict(cur, cached=False))
        except Exception:
            pass
        cur['cached'] = False
    else:
        cur['align_note'] = note or '未完成自动对轴'
        cur['timeline_suspect'] = True
    return cur


def _get_lyric_by_candidate_core(item, pid, cid, q=''):
    """按候选 id 直接取该候选的歌词（手动选择版本；q 为手动搜索关键词，用于候选池定位）。"""
    pid = (pid or '').strip().lower()
    cid = str(cid or '')
    if pid not in PROVIDER_MAP:
        return {'ok': False, 'error': '未知歌词源'}
    queries = _queries_for(item, q)
    dur = _it_dur(item)
    pool = _cand_search_pool(pid, queries)
    song = None
    for sn in pool:
        if _cand_id(sn, pid) == cid:
            song = sn
            break
    if not song:
        return {'ok': False, 'error': '没有找到该候选版本，请重新加载候选列表'}
    lines = _cand_fetch(pid, song)
    if not lines or len(lines) < 3:
        return {'ok': False, 'error': '该候选没有可用歌词'}
    ok_v, why = _validate_lines(lines, dur, True)
    res = {
        'ok': True, 'source': pid, 'source_name': PROVIDER_MAP[pid][0],
        'match': _cand_title(song, pid), 'lines': lines,
        'has_time': True, 'time_ok': ok_v, 'reason': (why if not ok_v else ''),
        'key': item.get('key') or item.get('bvid') or '', 'candidate': cid,
    }
    if (q or '').strip():
        res['manual_q'] = str(q).strip()
        res['manual_search'] = True
    if pid not in ('asr', 'bcut'):
        try:
            al_lines, al_off, al_note, al_ok = manual_audio_align(lines, item, dur, force=not ok_v)
            if al_lines is not None and (al_ok or ok_v):
                res['lines'] = al_lines
                if al_off:
                    res['auto_offset'] = al_off
                    res['seg_fitted'] = len(al_lines) < len(lines) - 2
                ok2, why2 = _validate_lines(al_lines, dur, True)
                res['time_ok'] = ok2
                if ok2:
                    res['reason'] = ''
                if al_note:
                    res['align_note'] = al_note
                if karaoke_relaxed_ok(al_lines, dur) and not ok2 and _is_karaoke_bgm(item):
                    res['time_ok'] = True
                    res['reason'] = ''
                    res['bgm_approx'] = True
        except Exception as e:
            app.log('candidate manual align err:', repr(e)[:80])
    res['lyric_ver'] = LYRIC_CACHE_VER
    res.update(_lines_time_info(res, dur))
    _attach_phonetics(res)
    try:
        _write_cache(res['key'], dict(res, cached=False))
    except Exception:
        pass
    return res
# ============================================================================
# v21 修复扩展：注音同步、GPU 本地快速 ASR、语种与词曲一致性（原版日语 LRC 套用）、中外对照翻译
# ============================================================================
import sys as _sys
import bisect as _bisect
import hashlib as _hashlib

_ALIGN_JOBS = {}
_ALIGN_JOBS_LOCK = threading.Lock()
_KEY_LOCKS_GUARD = threading.Lock()
_FAST_ASR_LOCKS = {}
_LANG_PROBE_LOCKS = {}
_NE_TR_CACHE = {}
_NE_TR_LOCK = threading.Lock()
_JA_KANA_RE = re.compile(r'[\u3040-\u30ff]')
_ASR_CACHE_V = 1


def _key_lock(registry, key):
    with _KEY_LOCKS_GUARD:
        lk = registry.get(key)
        if lk is None:
            lk = threading.Lock()
            registry[key] = lk
        return lk


def _job_set(key, name='', stage=None, pct=None, done=None, error=None, **kw):
    """维护模块级 _ALIGN_JOBS，记录对轴/识别任务各阶段实时进度。"""
    if not key:
        return
    try:
        import lyric_task_manager as _tm_j
        if error is not None and _tm_j.is_internal_cancel_text(error):
            kw['cancelled'] = True
            if not kw.get('cancel_reason'):
                kw['cancel_reason'] = str(error)[:120]
            error = ''
    except Exception:
        if error and ('已取消' in str(error) or 'superseded' in str(error)):
            error = ''
    now = time.time()
    with _ALIGN_JOBS_LOCK:
        j = _ALIGN_JOBS.get(key)
        if j is None:
            j = {'key': key, 'name': str(name or key)[:60], 'stage': '准备中', 'pct': 0.0,
                 'started': now, 'updated': now, 'done': False, 'error': ''}
            _ALIGN_JOBS[key] = j
        if name:
            j['name'] = str(name)[:60]
        if stage is not None:
            j['stage'] = str(stage)
        if pct is not None:
            try:
                j['pct'] = round(max(0.0, min(100.0, float(pct))), 1)
            except Exception:
                pass
        if done is not None:
            j['done'] = bool(done)
        if error is not None:
            j['error'] = str(error)[:160]
            if not error and done is False:
                kw.setdefault('cancelled', False)
        for k, v in kw.items():
            j[k] = v
        j['updated'] = now
        if len(_ALIGN_JOBS) > 80:
            for k0 in list(_ALIGN_JOBS.keys()):
                j0 = _ALIGN_JOBS.get(k0) or {}
                if j0.get('done') and now - float(j0.get('updated') or 0) > 120:
                    _ALIGN_JOBS.pop(k0, None)


def get_active_align_tasks():
    """返回当前正在执行的歌词对齐/本地识别任务（含刚完成 3 秒内的），供性能监控读取。"""
    now = time.time()
    out = []
    with _ALIGN_JOBS_LOCK:
        for k, j in list(_ALIGN_JOBS.items()):
            age = now - float(j.get('updated') or 0)
            if j.get('done') and age > 3.0:
                if age > 120:
                    _ALIGN_JOBS.pop(k, None)
                continue
            if not j.get('done') and age > 900:
                # 超过 15 分钟无任何进度更新的僵死记录不再当作活跃打轴任务展示
                continue
            d = dict(j)
            d['state'] = 'done' if d.get('done') else 'running'
            out.append(d)
    out.sort(key=lambda x: -float(x.get('started') or 0))
    return out


_TONE_MARK_RE = re.compile(r'[āáǎàēéěèīíǐìōóǒòūúǔùǜǚǜ]', re.I)
_KANA_PH_RE = re.compile(r'[\u3040-\u30ff]')
_NON_EN_LATIN_LANGS = {'pl', 'cs', 'sk', 'es', 'pt', 'fr', 'de', 'it', 'nl', 'sv', 'no', 'da', 'fi', 'hu', 'ro', 'tr', 'vi'}


def _phon_lines_hash(lines):
    """对各行文本计算 sha1 前 16 位（不含时间戳，仅反映文本内容与顺序）。"""
    arr = [_line_text_of(x) for x in (lines or [])]
    return _hashlib.sha1(json.dumps(arr, ensure_ascii=False).encode('utf-8')).hexdigest()[:16]


def _phon_entry_suspicious(txt, entry):
    """历史脏注音自检：假名行出中文拼音/声调，或纯 ASCII 英文行被误标成欧陆语种假拼写。"""
    if entry is None:
        return False
    if isinstance(entry, (list, tuple)):
        p_s = '' if entry[0] is None else str(entry[0])
        p_l = str(entry[1] or '') if len(entry) > 1 else ''
    else:
        p_s, p_l = str(entry), ''
    if not p_s:
        return False
    if _KANA_PH_RE.search(txt) and (p_l == 'zh' or _TONE_MARK_RE.search(p_s)):
        return True
    if txt and re.search(r'[A-Za-z]', txt) and not re.search(r'[^\x00-\x7f]', txt) and p_l in _NON_EN_LATIN_LANGS:
        return True
    return False


def _ensure_phonetics_synced(res):
    """保证 res['phonetics'] 与 res['lines'] 等长且对应当前文本（phon_ver + phon_hash 双重校验）。"""
    if not isinstance(res, dict):
        return res
    lines = res.get('lines')
    if not isinstance(lines, list):
        return res
    n = len(lines)
    ph = res.get('phonetics')
    ph_hash = _phon_lines_hash(lines)
    if n == 0:
        res['phonetics'] = []
        res['phon_ver'] = PHON_VER
        res['phon_hash'] = ph_hash
        return res
    if (res.get('phon_ver') == PHON_VER and isinstance(ph, list) and len(ph) == n
            and res.get('phon_hash') == ph_hash):
        dirty = False
        for i, x in enumerate(lines):
            if _phon_entry_suspicious(_line_text_of(x), ph[i]):
                dirty = True
                break
        if not dirty:
            return res
    try:
        import phonetics as phmod
        out = list(phmod.annotate_lines(lines) or [])
    except Exception as e:
        try:
            app.log('ensure phonetics failed:', repr(e)[:80])
        except Exception:
            pass
        out = []
    if len(out) < n:
        out.extend([None] * (n - len(out)))
    res['phonetics'] = out[:n]
    res['phon_ver'] = PHON_VER
    res['phon_hash'] = ph_hash
    return res


def _phonetics_synced_copy(res):
    """返回补齐 phonetics/phon_hash 的新 dict 副本（不原地改调用方/runner/缓存共享对象）。"""
    if not isinstance(res, dict):
        return res
    out = dict(res)
    lines = out.get('lines')
    if isinstance(lines, list):
        out['lines'] = [_copy_lyric_val(x) for x in lines]
    ph = out.get('phonetics')
    if isinstance(ph, list):
        out['phonetics'] = [_copy_lyric_val(x) for x in ph]
    try:
        _ensure_phonetics_synced(out)
    except Exception:
        pass
    return out


def _filter_trans_dict_by_keep(tr, src_lines, keep):
    kept_ts = [_line_time_of(src_lines[i]) for i in keep]
    kept_raw_t = {str(src_lines[i].get('t')) if isinstance(src_lines[i], dict)
                  else (str(src_lines[i][0]) if isinstance(src_lines[i], (list, tuple)) and src_lines[i] else '')
                  for i in keep}
    out = {}
    for k, v in tr.items():
        try:
            fk = float(k)
        except Exception:
            if str(k) in kept_raw_t:
                out[k] = _copy_lyric_val(v)
            continue
        if any(abs(fk - kt) <= 1e-3 for kt in kept_ts):
            out[k] = _copy_lyric_val(v)
    return out


def _filter_ml_record_by_keep(ml, keep, old_n):
    if not isinstance(ml, dict):
        return ml
    m2 = dict(ml)
    tmap = ml.get('translations')
    if isinstance(tmap, dict):
        t2 = {}
        for lg, ent in tmap.items():
            if isinstance(ent, dict):
                arr = ent.get('trans')
                if isinstance(arr, list):
                    if len(arr) == old_n:
                        e2 = dict(ent)
                        e2['trans'] = [_copy_lyric_val(arr[i]) for i in keep]
                        t2[lg] = e2
                else:
                    t2[lg] = dict(ent)
            else:
                t2[lg] = _copy_lyric_val(ent)
        m2['translations'] = t2
    return m2


def _sanitize_lyric_result(res, item=None):
    """纯内存清洗返回给前端的非唱词脏行（♪/版权/制作名单/标题头），同步过滤 trans/phonetics/ml_record。
    绝不写磁盘缓存、不跑 ASR、不修改任何保留行的时间戳，也不原地改调用方对象。清洗后不足 2 行则保留原 lines。"""
    if not isinstance(res, dict):
        return res
    try:
        out = dict(res)
        lines = res.get('lines')
        if not isinstance(lines, list) or not lines:
            out['lines'] = [] if isinstance(lines, list) else lines
            if isinstance(lines, list):
                try:
                    _ensure_phonetics_synced(out)
                except Exception:
                    pass
            return out
        old_n = len(lines)
        keep, drop_idx = _non_sing_keep_indices(lines, item=item)
        applied = bool(drop_idx) and len(keep) >= 2
        if applied:
            out['lines'] = [_copy_lyric_val(lines[i]) for i in keep]
            tr = res.get('trans')
            if isinstance(tr, list):
                if len(tr) == old_n:
                    out['trans'] = [_copy_lyric_val(tr[i]) for i in keep]
                elif tr:
                    out.pop('trans', None)
            elif isinstance(tr, dict):
                out['trans'] = _filter_trans_dict_by_keep(tr, lines, keep)
            ph = res.get('phonetics')
            if isinstance(ph, list) and len(ph) == old_n:
                out['phonetics'] = [_copy_lyric_val(ph[i]) for i in keep]
                out['phon_ver'] = PHON_VER
                out['phon_hash'] = _phon_lines_hash(out['lines'])
            else:
                out.pop('phonetics', None)
                out.pop('phon_hash', None)
            if isinstance(res.get('ml_record'), dict):
                out['ml_record'] = _filter_ml_record_by_keep(res.get('ml_record'), keep, old_n)
            if 'line_count' in out:
                out['line_count'] = len(out['lines'])
            if 'last_time' in out and out['lines']:
                _ts = [float(x[0]) for x in out['lines']
                       if isinstance(x, (list, tuple)) and x and x[0] is not None]
                if _ts:
                    out['last_time'] = round(max(_ts), 2)
            out['sanitized_non_sing_lines'] = len(drop_idx)
        else:
            out['lines'] = [_copy_lyric_val(x) for x in lines]
        try:
            _ensure_phonetics_synced(out)
        except Exception:
            pass
        if applied and isinstance(out.get('ml_record'), dict):
            m2 = dict(out['ml_record'])
            m2['phon_ver'] = out.get('phon_ver')
            m2['phonetic_lines'] = sum(1 for x in (out.get('phonetics') or []) if x)
            if 'lines_hash' in m2:
                m2['lines_hash'] = _lines_text_hash(out['lines'])
            out['ml_record'] = m2
        return out
    except Exception:
        try:
            return dict(res)
        except Exception:
            return res


def repair_cached_non_sing_lines(key, apply=False):
    """安全修复磁盘缓存中的非唱词脏行。默认 apply=False 纯只读 dry-run（不走 _read_cache、绝不写盘）。
    apply=True 时先备份 <key>.json.bak_before_w25_sanitize（不覆盖已有备份），仅删非唱词行并原子写回，
    保留 manual_aligned 等全部元数据与保留行原时间戳，同步 trans/phonetics/phon_hash。"""
    k = str(key or '')
    path = _cache_path(k)
    out_base = {'key': k, 'ok': False, 'would_drop': [], 'kept_count': 0, 'applied': False}
    try:
        with open(path, 'r', encoding='utf-8') as f:
            raw_text = f.read()
        data = json.loads(raw_text)
    except Exception as e:
        out_base['error'] = str(e)[:120]
        return out_base
    if not isinstance(data, dict) or not isinstance(data.get('lines'), list):
        out_base['error'] = '缓存结构无效'
        return out_base
    lines = data['lines']
    old_n = len(lines)
    keep, drop_idx = _non_sing_keep_indices(lines, item=None)
    can_clean = bool(drop_idx) and len(keep) >= 2
    info = dict(out_base)
    info.update({
        'ok': True,
        'before_n': old_n,
        'kept_count': len(keep) if can_clean else old_n,
        'would_drop': [[i, _line_time_of(lines[i]), _line_text_of(lines[i])] for i in (drop_idx if can_clean else [])],
    })
    if not apply:
        info['path'] = path
        return info
    if not can_clean:
        info['reason'] = '无非唱词行或清洗后不足2行，未改动'
        return info
    import shutil
    bak = path + '.bak_before_w25_sanitize'
    try:
        if not os.path.exists(bak):
            shutil.copy2(path, bak)
        info['backup'] = bak
        cleaned = _sanitize_lyric_result(data, item=None)
        if len(cleaned.get('lines') or []) != len(keep):
            raise RuntimeError('cleaned lines count mismatch')
        _ensure_phonetics_synced(cleaned)
        cleaned['phon_hash'] = _phon_lines_hash(cleaned['lines'])
        tmp_p = path + '.w25_sanitize.%d.tmp' % os.getpid()
        with open(tmp_p, 'w', encoding='utf-8') as wf:
            json.dump(cleaned, wf, ensure_ascii=False)
        os.replace(tmp_p, path)
        with _LOCK:
            _MEM[k] = cleaned
        info.update({'applied': True, 'after_n': len(cleaned['lines'])})
        return info
    except Exception as e:
        info['error'] = str(e)[:160]
        return info


# ----------------------------------------------------------------------------
# 本地 GPU ASR：模型签名、音频源解析、快速全曲识别（带进度与并发锁）
# ----------------------------------------------------------------------------
def _asr_model_sig():
    """当前 ASR 模型标识（梯度预算档：按实际解析的模型目录、mtime、设备、精度与 beam 生成签名，跨档位自动隔离缓存）。"""
    try:
        import media_tier_policy as _mtp
        p = _mtp.resolve_asr_plan()
        if p.get('model_dir'):
            return _mtp.make_asr_sig(p['model_dir'], p.get('model_id'), p.get('device'),
                                     p.get('compute_type'), p.get('beam_size'))
    except Exception:
        pass
    parts = []
    try:
        import hw_policy
        info = hw_policy.effective_asr_model_info(manual=False) or {}
        d = str(info.get('dir') or '')
        parts.append('eff_id:%s' % str(info.get('id') or ''))
        parts.append('cuda:%d' % (1 if hw_policy.has_cuda() else 0))
        if d:
            parts.append('dir:' + os.path.abspath(d))
            mp = os.path.join(d, 'model.bin')
            if os.path.isfile(mp):
                parts.append('model_mtime:%.3f' % os.path.getmtime(mp))
            if info.get('downgraded_for_cpu'):
                parts.append('cpu_down:1')
    except Exception:
        pass
    if not parts:
        try:
            env_d = (os.environ.get('BM_ASR_MODEL_DIR') or '').strip()
            if env_d:
                parts.append('env:' + env_d)
        except Exception:
            pass
    return '|'.join(parts) or 'default'


def _asr_py_exe():
    try:
        import hw_policy
        py, _pk = hw_policy.select_asr_python()
        if py:
            return py
    except Exception:
        pass
    py_exe = _sys.executable or 'python'
    if py_exe.lower().endswith('pythonw.exe'):
        cand = os.path.join(os.path.dirname(py_exe), 'python.exe')
        if os.path.isfile(cand):
            py_exe = cand
    return py_exe


def _asr_anchor_cmd(out, src, max_sec, is_local, full, lang=''):
    """统一构造 asr_anchor 子进程命令：EXE 下走 --bm-asr-anchor 重入，源码下选 ABI 匹配的 python.exe。"""
    try:
        import hw_policy
        return hw_policy.build_asr_anchor_cmd(out, src, max_sec, is_local, full, lang=lang)
    except Exception:
        ms = str(int(max_sec)) if max_sec is not None else '0'
        tail = [str(out), str(src), ms, '1' if is_local else '0', 'full' if full else 'std', str(lang or '')]
        if getattr(_sys, 'frozen', False) or getattr(paths, 'IS_FROZEN', False):
            return [_sys.executable, '--bm-asr-anchor'] + tail
        sp = os.path.join(paths.SOURCE_DIR, 'asr_anchor.py')
        return [_asr_py_exe(), sp] + tail


def _asr_child_env(sep_tag='mix'):
    try:
        import hw_policy
        env = hw_policy.asr_subprocess_env()
    except Exception:
        env = dict(os.environ)
    try:
        import media_tier_policy as _mtp
        return _mtp.apply_asr_env(env or dict(os.environ), sep_tag=sep_tag)
    except Exception:
        return env


def _asr_plan_uses_cuda():
    """当前媒体预算档解析出的 ASR 是否实际使用 GPU（区别于机器是否有显卡；eco 档在有显卡机器上也走 CPU）。"""
    try:
        import media_tier_policy as _mtp
        return bool(_mtp.plan_uses_cuda())
    except Exception:
        return _has_cuda_ok()


def _asr_child_cwd():
    try:
        d = paths.dir('asr')
        os.makedirs(d, exist_ok=True)
        return d
    except Exception:
        try:
            return LYRIC_DIR
        except Exception:
            return None


def _has_cuda_ok():
    """当前机器是否具备可用 CUDA/NVIDIA 加速；探测失败时保守按无卡(CPU 降级)处理，绝不假定有 GPU。"""
    try:
        import hw_policy
        return bool(hw_policy.has_cuda())
    except Exception:
        return False


def _local_asr_block_reason():
    """返回本地 ASR 不可用原因（'' 表示运行库与模型均已就绪可用）。永不抛异常。"""
    try:
        import hw_policy
        if not hw_policy.asr_runtime_ready():
            return '本地识别组件尚未安装，可在「✨ AI引擎」安装后使用'
        if not hw_policy.resolve_asr_model_dir():
            return '本地识别模型尚未下载，可在「✨ AI引擎」安装后使用'
        return ''
    except Exception:
        return ''


def _resolve_asr_audio(item):
    """返回 (audio_src, is_local)；优先本地缓存音频，其次 B 站播放地址。"""
    key = item.get('key') or item.get('bvid') or ''
    try:
        import cache_media as cm
        lp = cm.local_audio_path(key)
        if lp and os.path.isfile(lp):
            return lp, True
    except Exception:
        pass
    for src_key in ('local_path', 'audio_path', 'file_path'):
        v = item.get(src_key)
        if v and os.path.isfile(str(v)):
            return str(v), True
    try:
        pu = app.fetch_playurl(item, aq=30216)
        urls = (pu or {}).get('urls') or []
        if urls:
            return urls[0], False
    except Exception as e:
        app.log('fetch playurl for local asr err:', repr(e)[:100])
    return None, False


def _fast_local_asr_path(key):
    return os.path.join(LYRIC_DIR, _safe_key(key) + '.local_asr.json')


def _fast_asr_cache_ok(d, lang_req, sig, max_sec, dur):
    if not isinstance(d, dict) or not d.get('ok') or d.get('cache_v') != _ASR_CACHE_V:
        return False
    d_lr = str(d.get('lang_req') or '')
    if d_lr != lang_req:
        # 自动语种识别结果若整曲就是 lang_req（如识别出的 langs 全是 ja），也可复用于强制该语种
        if not (lang_req and not d_lr and str(d.get('lang') or '') == lang_req):
            return False
    if not _asr_sig_compatible(d.get('model_sig'), ref_sig=sig):
        return False
    lines = d.get('lines') or []
    if not lines:
        return False
    if max_sec and max_sec > 0:
        cov = float(d.get('dur') or 0) or max([float(x[0]) for x in lines if x] or [0.0])
        want_cov = min(max_sec, dur) if dur and dur > 0 else max_sec
        if cov < want_cov * 0.88:
            return False
    return True


def _sync_linewise_chars_from_asr(key, d):
    """把 full ASR 产出的逐字 chars 同步到逐句打轴缓存 .linewise_asr.json，避免重复转写。"""
    try:
        chs = d.get('chars') or []
        if len(chs) < 30:
            return
        lines = d.get('lines') or []
        cov = float(d.get('dur') or 0) or max([float(x[0]) for x in lines if x] or [0.0])
        p = _lw_asr_cache_path(key)
        if os.path.isfile(p):
            try:
                with open(p, 'r', encoding='utf-8') as rf:
                    old = json.load(rf)
                if (old.get('ok') and len(old.get('chars') or []) >= 30 and float(old.get('covered_sec') or 0) >= cov * 0.95
                        and str(old.get('model_sig') or '') == str(d.get('model_sig') or '')):
                    old_lr = str(old.get('asr_lang') or '')
                    new_lr = str(d.get('lang') or '')
                    if old_lr and (not new_lr or old_lr == new_lr):
                        return
            except Exception:
                pass
        payload = {
            'ok': True, 'gmv_asr_v': 2, 'lines': lines, 'chars': chs,
            'covered_sec': round(cov, 2), 'lw_v': _LW_CACHE_VER, 'asr_lang': d.get('lang') or '',
            'model_sig': d.get('model_sig') or _asr_model_sig(), 'tier_sep': d.get('tier_sep') or 'mix',
            'ts': time.time(),
        }
        tmp = p + '.tmp.%d' % os.getpid()
        with open(tmp, 'w', encoding='utf-8') as wf:
            json.dump(payload, wf, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception as e:
        app.log('sync linewise chars err:', repr(e)[:80])


def _poll_prog_file(prog_path):
    try:
        if os.path.isfile(prog_path):
            with open(prog_path, 'r', encoding='utf-8') as pf:
                return json.load(pf)
    except Exception:
        pass
    return None


_ASR_REFRESH_WARNED = set()
_ASR_REFRESH_LOCK = threading.Lock()
_ASR_REFRESH_CFG = {'tail_min_ratio': 0.90, 'cap_lo': 294.0, 'cap_hi': 306.0, 'cap_tail_min': 10.0,
                    'head_abs': 8.0, 'head_rel': 0.08}


def _asr_cache_refresh_plan(d, dur=None, key=''):
    """[asr-refresh-plan] 已缓存 ASR 的时间覆盖明显短于音频（尾部 <90% / 300s 封顶 / 头部缺失）时给出刷新建议并告警一次；
    只记录计划，不自动重跑。返回 plan dict 或 None；绝不抛异常。"""
    try:
        if not isinstance(d, dict) or d.get('ok') is False:
            return None
        dur = float(dur or d.get('dur') or 0) or 0.0
        if dur <= 20.0:
            return None
        lines = d.get('lines') or []
        t_lo, t_hi = None, None
        for x in lines:
            try:
                t0 = float(x[0])
                t1 = float(x[2]) if len(x) > 2 and x[2] is not None else t0
                if t_lo is None or t0 < t_lo:
                    t_lo = t0
                if t_hi is None or t1 > t_hi:
                    t_hi = t1
            except Exception:
                continue
        if t_hi is None or t_hi <= 0:
            return None
        cfg = _ASR_REFRESH_CFG
        flags = []
        if t_hi < dur * cfg['tail_min_ratio'] - 1e-6:
            flags.append('tail_uncovered')
        if cfg['cap_lo'] <= t_hi <= cfg['cap_hi'] and dur > t_hi + cfg['cap_tail_min']:
            if 'tail_uncovered' not in flags:
                flags.append('tail_uncovered')
            flags.append('cap_300s_suspect')
        head_thr = max(cfg['head_abs'], dur * cfg['head_rel'])
        if t_lo is not None and t_lo > head_thr:
            flags.append('head_uncovered')
        if not flags:
            return None
        plan = {
            'action': 'refresh_asr_once', 'key': str(key or ''), 'flags': flags,
            'covered_t0': round(float(t_lo or 0.0), 2), 'covered_t1': round(float(t_hi), 2),
            'duration': round(dur, 2), 'covered_ratio': round(float(t_hi) / dur, 3),
            'expected_gain_sec': round(max(0.0, dur - float(t_hi)), 1) if ('tail_uncovered' in flags) else 0.0,
            'head_gap_sec': round(float(t_lo or 0.0), 2) if ('head_uncovered' in flags) else 0.0,
            'note': '仅建议刷新一次 ASR（手动强制重建/清理该 key 缓存），不自动重跑',
        }
        wkey = (str(key or ''), round(dur, 1), tuple(flags))
        try:
            with _ASR_REFRESH_LOCK:
                first = wkey not in _ASR_REFRESH_WARNED
                if first:
                    _ASR_REFRESH_WARNED.add(wkey)
            if first:
                app.log('[asr-refresh-plan] key=%s flags=%s covered=%.1f/%.1fs ratio=%.2f (仅建议，不自动重跑)'
                        % (plan['key'], ','.join(flags), plan['covered_t1'], plan['duration'], plan['covered_ratio']))
        except Exception:
            pass
        return plan
    except Exception:
        return None


def _read_fast_asr_cache(key, cache_p, lang_req, sig, max_sec_f, dur):
    try:
        with open(cache_p, 'r', encoding='utf-8') as rf:
            d = json.load(rf)
        if _fast_asr_cache_ok(d, lang_req, sig, max_sec_f, dur):
            _sync_linewise_chars_from_asr(key, d)
            out = dict(d)
            out['from_cache'] = True
            try:
                _plan = _asr_cache_refresh_plan(d, dur, key)
                if _plan:
                    out['asr_refresh_plan'] = _plan
            except Exception:
                pass
            return out
    except Exception:
        pass
    return None


def _fast_local_asr(item, lang=None, rebuild=False, max_sec=0, manual=True):
    """本机全曲识别（asr_anchor full 模式）。
    manual=True：手动重建/手动对轴，前台等待并轮询进度（带超时保护）；
    manual=False：自动兜底场景。有 CUDA 时前台快速同步返回（通常 2~15s）；
                 无 CUDA 纯 CPU 时转后台 daemon 线程执行，前台立即返回 pending=True，不阻塞播放与歌词接口。
    """
    try:
        import lyric_task_manager as _ltm
        if _ltm.forbid_local_asr():
            return {'ok': False, 'forbidden': True, 'error': '当前纯平台匹配阶段禁用本地 ASR'}
        if _ltm.is_current_thread_cancelled(item.get('key') or item.get('bvid') if isinstance(item, dict) else ''):
            return {'ok': False, 'cancelled': True, 'error': '本地识别已取消'}
    except Exception:
        pass
    if not item:
        return {'ok': False, 'error': '曲目不存在'}
    key = item.get('key') or item.get('bvid') or ''
    name = str(item.get('title') or key)
    lang_req = str(lang or '').strip().lower()
    if lang_req in ('auto', 'none', 'null'):
        lang_req = ''
    dur = _it_dur(item)
    max_sec_f = float(max_sec or 0)
    sig = _asr_model_sig()
    cache_p = _fast_local_asr_path(key)
    lk = _key_lock(_FAST_ASR_LOCKS, key)
    if not manual and not rebuild:
        try:
            import moni_log as _ml
            if _ml.gpu_guard_busy() and not _ml.gpu_guard_in_slot():
                return {'ok': False, 'pending': True, 'asr_busy': True,
                        'error': '已有本地识别任务正在占用 GPU，本次自动兜底延后（避免多曲并发抢显卡）'}
        except Exception:
            pass

    if not manual and not _asr_plan_uses_cuda():
        if not rebuild:
            d0 = _read_fast_asr_cache(key, cache_p, lang_req, sig, max_sec_f, dur)
            if d0 is not None:
                return d0
        block_reason = _local_asr_block_reason()
        if block_reason:
            _job_set(key, name=name, stage='本地识别未部署', pct=0, done=True, error=block_reason)
            return {'ok': False, 'error': block_reason, 'code': 'asr_not_ready'}
        if not lk.acquire(blocking=False):
            return {'ok': False, 'pending': True,
                    'error': '本地识别正在后台进行，完成后自动更新，可先查看当前歌词'}
        _job_set(key, name=name, stage='纯CPU模式后台识别准备中', pct=1, done=False, error='')

        def _bg():
            try:
                res = _fast_local_asr_locked(item, key, name, lang_req, rebuild, max_sec_f, dur, sig, cache_p,
                                             manual=False)
                # 后台识别完成后写入正式歌词缓存（不覆盖已匹配到的优质原曲 LRC 或手动对轴结果），刷新即见
                if (isinstance(res, dict) and res.get('ok') and res.get('lines')
                        and not lang_req and len(res.get('lines') or []) >= 3):
                    try:
                        cur_f = _read_cache(key)
                        good_cur = bool(cur_f and cur_f.get('ok') and cur_f.get('lines')
                                        and (cur_f.get('source') in _LRC_SRC_SET or cur_f.get('manual_aligned')
                                             or cur_f.get('ja_matched'))
                                        and cur_f.get('source') != 'asr_local')
                        if not good_cur:
                            asr_out = _asr_lyric_result(item, res, lang_lbl=str(res.get('lang') or ''))
                            asr_out.update({'lyric_ver': LYRIC_CACHE_VER, 'key': key, 'cached': False})
                            _ensure_phonetics_synced(asr_out)
                            _write_cache(key, dict(asr_out, cached=False))
                    except Exception as e0:
                        app.log('bg asr write formal cache err:', repr(e0)[:80])
            except Exception as e:
                app.log('bg fast local asr err:', repr(e)[:120])
                _job_set(key, name=name, stage='后台识别异常结束', pct=100, done=True, error=repr(e)[:100])
            finally:
                try:
                    lk.release()
                except Exception:
                    pass

        try:
            t = threading.Thread(target=_bg, daemon=True, name='local-asr-cpu-bg')
            t.start()
        except Exception as e:
            try:
                lk.release()
            except Exception:
                pass
            _job_set(key, name=name, stage='后台识别启动失败', pct=0, done=True, error=repr(e)[:100])
            return {'ok': False, 'error': '后台识别启动失败：%s' % str(e)[:80]}
        return {'ok': False, 'pending': True,
                'error': '纯 CPU 模式下本地全曲识别已在后台进行，完成后自动更新，可先查看当前歌词'}

    while not lk.acquire(timeout=0.2):
        try:
            import lyric_task_manager as _ltm
            if _ltm.is_current_thread_cancelled(key):
                return {'ok': False, 'cancelled': True, 'error': '本地识别排队等待已取消'}
        except Exception:
            pass
    try:
        return _fast_local_asr_locked(item, key, name, lang_req, rebuild, max_sec_f, dur, sig, cache_p,
                                      manual=bool(manual))
    finally:
        try:
            lk.release()
        except Exception:
            pass


def _fast_local_asr_locked(item, key, name, lang_req, rebuild, max_sec_f, dur, sig, cache_p, manual=True):
    """持有 key 锁时执行的全曲 ASR 主体（缓存复查 -> 运行库检查 -> 子进程轮询 -> 写缓存）。"""
    if not rebuild:
        d0 = _read_fast_asr_cache(key, cache_p, lang_req, sig, max_sec_f, dur)
        if d0 is not None:
            return d0

    block_reason = _local_asr_block_reason()
    if block_reason:
        _job_set(key, name=name, stage='本地识别未部署', pct=0, done=True, error=block_reason)
        return {'ok': False, 'error': block_reason, 'code': 'asr_not_ready'}

    src, is_local = _resolve_asr_audio(item)
    if not src:
        _job_set(key, name=name, stage='未获取到音频', pct=0, done=True, error='无法获取音频地址')
        return {'ok': False, 'error': '无法获取音频地址'}

    has_cuda_now = _asr_plan_uses_cuda()
    _job_set(key, name=name, stage='准备本地识别音频', pct=2, done=False, error='', lang=lang_req or 'auto')
    tmp_out = os.path.join(LYRIC_DIR, '%s.local_asr_run.%d.%d.json' % (
        _safe_key(key), os.getpid(), int(time.time() * 1000) % 10000000))
    prog_p = tmp_out + '.prog'
    for p0 in (tmp_out, prog_p):
        try:
            if os.path.isfile(p0):
                os.remove(p0)
        except Exception:
            pass

    # 未显式指定语种时优先采用本地语种探测结果（前奏长鼓点会把自动语言检测带偏成英文，导致中文歌唱成拼音英文）
    lang_eff = str(lang_req or '').strip()
    if not lang_eff:
        try:
            lp_p = os.path.join(LYRIC_DIR, _safe_key(key) + '.langprobe.json')
            if os.path.isfile(lp_p):
                with open(lp_p, 'r', encoding='utf-8') as _lpf:
                    _lpd = json.load(_lpf)
                _lpl = str((_lpd or {}).get('lang') or '').strip().lower()
                if _lpd and _lpd.get('ok') and re.match(r'^[a-z]{2,3}$', _lpl) and _lpl != 'auto':
                    lang_eff = _lpl
        except Exception:
            pass
    cmd = _asr_anchor_cmd(tmp_out, src, (int(max_sec_f) if max_sec_f > 0 else 0), is_local, True, lang_eff)
    if has_cuda_now:
        eff_timeout = max(240.0, min(900.0, (max_sec_f or dur or 240.0) * 1.5 + 120.0))
    elif manual:
        # 手动点击在纯 CPU 上允许前台跑，但有明确上限保护，绝不无限挂起
        eff_timeout = min(420.0, max(180.0, (max_sec_f or dur or 180.0) * 1.2 + 60.0))
    else:
        # 后台 CPU 全曲识别不阻塞前台，给足合理完成时间但仍设硬超时
        eff_timeout = min(900.0, max(300.0, (max_sec_f or dur or 240.0) * 2.0 + 90.0))
    try:
        import moni_log as _ml_st_asr
        _ml_st_asr.record_task_start('asr', '本地全曲语音识别', key=key, title=name,
                                     gpu=bool(has_cuda_now),
                                     detail='开始本机全曲识别；key=%s；标题=%s；手动=%s；设备=%s' % (
                                         key, str(name)[:40], '是' if manual else '否', 'GPU' if has_cuda_now else 'CPU'))
    except Exception:
        pass
    t_start = time.time()
    proc = None
    try:
        # 进入全局 GPU 唯一槽位执行（GpuGuard 串行 + 冷却 + 外部高负载让路，同线程重入安全）
        with _gpu_heavy_slot('本机全曲字幕识别 ' + str(name)[:30], kind='asr', timeout=180):
            t_start = time.time()  # 拿到 GPU 槽位后再计时，排队等待不占用识别超时预算
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    env=_asr_child_env(), cwd=_asr_child_cwd(),
                                    creationflags=(0x08000000 if os.name == 'nt' else 0))
            last_stage = ''
            last_pct = 2.0
            t_enter_asr = time.time()
            while True:
                rc = proc.poll()
                now = time.time()
                try:
                    import lyric_task_manager as _ltm
                    if _ltm.is_current_thread_cancelled(key) or _ltm.is_key_invalidated_since(key, t_enter_asr):
                        try:
                            proc.kill()
                            proc.wait(timeout=5)
                        except Exception:
                            pass
                        _job_set(key, name=name, stage='本地识别已取消', pct=last_pct, done=True, error='已取消本地识别')
                        return {'ok': False, 'cancelled': True, 'error': '本地识别已取消（切歌/强制刷新）'}
                except ImportError:
                    pass
                except Exception:
                    pass
                pr = _poll_prog_file(prog_p)
                if pr:
                    stg = str(pr.get('stage') or '本机识别歌词')
                    p_pct = float(pr.get('pct') or 0)
                    mapped_pct = min(96.0, max(4.0, 4.0 + p_pct * 0.92))
                    last_pct = max(last_pct, mapped_pct)
                    last_stage = stg
                    _job_set(key, name=name, stage=stg, pct=last_pct,
                             done_sec=pr.get('done_sec'), total_sec=pr.get('total_sec'),
                             device=pr.get('device'), compute=pr.get('compute'),
                             beam_size=pr.get('beam_size'), lines_found=pr.get('lines'))
                else:
                    _job_set(key, name=name, stage=(last_stage if now - t_start > 8 else '提取音频并加载模型'),
                             pct=max(last_pct, min(15.0, 3.0 + (now - t_start) * 1.2)))
                if rc is not None:
                    break
                if now - t_start > eff_timeout:
                    try:
                        proc.kill()
                        proc.wait(timeout=5)
                    except Exception:
                        pass
                    terr = '本地 ASR 识别超时' if has_cuda_now else '纯 CPU 模式本地识别超时（可稍后手动重试或切换轻量模型）'
                    _job_set(key, name=name, stage='本地识别超时', pct=last_pct, done=True, error=terr)
                    return {'ok': False, 'error': terr}
                time.sleep(0.25)

            if not os.path.isfile(tmp_out):
                err_txt = ''
                try:
                    _o, e_b = proc.communicate(timeout=5)
                    err_txt = (e_b or b'').decode('utf-8', 'replace')[-240:]
                except Exception:
                    pass
                _job_set(key, name=name, stage='本地识别失败', done=True, error=err_txt or '子进程未产出结果')
                return {'ok': False, 'error': ('本地识别子进程失败 ' + err_txt[:120]).strip()}
            try:
                with open(tmp_out, 'r', encoding='utf-8') as rf:
                    d = json.load(rf)
            except Exception as e:
                _job_set(key, name=name, stage='本地识别结果损坏', done=True, error=repr(e)[:100])
                return {'ok': False, 'error': '本地识别结果读取失败'}
            if not d.get('ok'):
                emsg = str(d.get('error') or '识别失败')
                _job_set(key, name=name, stage='本地识别失败', done=True, error=emsg[:100])
                return {'ok': False, 'error': emsg, 'code': d.get('code') or ''}

            _job_set(key, name=name, stage='整理歌词时间轴', pct=97, done=False)
            lines = d.get('lines') or []
            cov = float(d.get('dur') or 0) or max([float(x[2] if len(x) > 2 else x[0]) for x in lines if x] or [0.0])
            out = {
                'ok': True, 'cache_v': _ASR_CACHE_V, 'key': key,
                'lang_req': lang_eff, 'model_sig': d.get('model_sig') or sig, 'max_sec': max_sec_f,
                'lines': lines, 'chars': d.get('chars') or [],
                'langs': d.get('langs') or [], 'lang': d.get('lang') or lang_req or '',
                'dur': round(cov, 2), 'device': d.get('device') or '', 'compute': d.get('compute') or '',
                'beam_size': d.get('beam_size'), 'model_id': d.get('model_id') or '',
                'tier_sep': d.get('tier_sep') or 'mix',
                'took': d.get('took') or round(time.time() - t_start, 2),
                'ts': time.time(), 'from_cache': False,
            }
            tmp_w = cache_p + '.tmp.%d' % os.getpid()
            with open(tmp_w, 'w', encoding='utf-8') as wf:
                json.dump(out, wf, ensure_ascii=False)
            os.replace(tmp_w, cache_p)
            _ml_art('lyric', key, name, [cache_p], lines_count=len(lines),
                    extra={'source': 'asr_local', 'label': '本地AI识别缓存'})
            _ml_log('asr', '本地全曲语音识别',
                    detail='「%s」本地识别完成：%d 行，语言=%s，设备=%s，耗时 %.1fs' % (
                        name, len(lines), out.get('lang') or '-', out.get('device') or '-', float(out.get('took') or 0)),
                    duration_ms=float(out.get('took') or 0) * 1000.0, files=[cache_p], status='ok')
            _sync_linewise_chars_from_asr(key, out)
            _job_set(key, name=name, stage='本地识别完成', pct=100, done=True, error='')
            return dict(out)
    except Exception as e:
        _job_set(key, name=name, stage='本地识别异常', done=True, error=repr(e)[:120])
        return {'ok': False, 'error': '本地识别异常：%s' % str(e)[:100]}
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:
                pass
        for p0 in (tmp_out, prog_p):
            try:
                if os.path.isfile(p0):
                    os.remove(p0)
            except Exception:
                pass


# ----------------------------------------------------------------------------
# 快速语种探测（前 32 秒非 full 模式）
# ----------------------------------------------------------------------------
def _quick_lang_probe(item, max_sec=32, lang_force=None):
    """用 asr_anchor.py 非 full 模式快速识别前几秒真实语种与文本片段，缓存到 .langprobe.json。
    未部署本地 ASR 时返回 None，让 get_lyrics 继续走曲库匹配；无 CUDA 时缩短探测秒数与超时。"""
    try:
        import lyric_task_manager as _ltm
        if _ltm.forbid_local_asr():
            return None
    except Exception:
        pass
    if not item:
        return None
    key = item.get('key') or item.get('bvid') or ''
    lang_force_s = str(lang_force or '').strip().lower()
    if lang_force_s in ('auto', 'none', 'null'):
        lang_force_s = ''
    has_cuda_now = _has_cuda_ok()
    try:
        max_sec_i = int(max_sec or 32)
    except Exception:
        max_sec_i = 32
    if max_sec_i <= 0:
        max_sec_i = 32
    if not has_cuda_now:
        max_sec_i = max(1, min(max_sec_i, 22))
    probe_timeout = 150 if has_cuda_now else 75
    dur = _it_dur(item)
    want_cov = min(max_sec_i, dur) if dur and dur > 0 else max_sec_i
    cp = os.path.join(LYRIC_DIR, _safe_key(key) + '.langprobe.json')
    lock = _key_lock(_LANG_PROBE_LOCKS, key)
    with lock:
        try:
            if os.path.isfile(cp) and time.time() - os.path.getmtime(cp) < 7 * 86400:
                with open(cp, 'r', encoding='utf-8') as rf:
                    d = json.load(rf)
                if (d.get('ok') and str(d.get('lang_force') or '') == lang_force_s
                        and float(d.get('max_sec') or 0) >= max_sec_i - 1
                        and (float(d.get('decoded_sec') or want_cov) >= want_cov * 0.85 or d.get('lines') is not None)):
                    return d
        except Exception:
            pass

        # 本地识别未安装/模型未下载时直接跳过探测（返回 None），绝不阻塞普通网易云/B站歌词流程
        if _local_asr_block_reason():
            return None

        src, is_local = _resolve_asr_audio(item)
        if not src:
            return None
        tmp_out = os.path.join(LYRIC_DIR, '%s.langprobe_run.%d.%d.json' % (
            _safe_key(key), os.getpid(), int(time.time() * 1000) % 10000000))
        prog_p = tmp_out + '.prog'
        cmd = _asr_anchor_cmd(tmp_out, src, str(max_sec_i), is_local, False, lang_force_s)
        d = None
        try:
            t_probe_enter = time.time()
            with _gpu_heavy_slot('语种探测 ' + str(item.get('title') or key)[:30], kind='asr'):
                proc_lp = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                           env=_asr_child_env(), cwd=_asr_child_cwd(),
                                           creationflags=(0x08000000 if os.name == 'nt' else 0))
                while proc_lp.poll() is None:
                    _ab_lp = False
                    try:
                        import lyric_task_manager as _ltm_lp
                        _ab_lp = bool(_ltm_lp.is_current_thread_cancelled(key)
                                      or _ltm_lp.is_key_invalidated_since(key, t_probe_enter))
                    except Exception:
                        _ab_lp = False
                    if _ab_lp or (time.time() - t_probe_enter > probe_timeout):
                        try:
                            proc_lp.kill()
                            proc_lp.wait(timeout=5)
                        except Exception:
                            pass
                        app.log('quick lang probe killed by %s key=%s' % ('cancel' if _ab_lp else 'timeout', key))
                        return None
                    time.sleep(0.2)
                try:
                    proc_lp.communicate(timeout=3)
                except Exception:
                    pass
            if not os.path.isfile(tmp_out):
                return None
            with open(tmp_out, 'r', encoding='utf-8') as rf:
                d = json.load(rf)
        except Exception as e:
            app.log('quick lang probe err:', repr(e)[:100])
            return None
        finally:
            for p0 in (tmp_out, prog_p):
                try:
                    if os.path.isfile(p0):
                        os.remove(p0)
                except Exception:
                    pass

        if not isinstance(d, dict) or not d.get('ok'):
            return None
        raw_lines = []
        for x in (d.get('lines') or []):
            if isinstance(x, (list, tuple)) and len(x) >= 2:
                tx = str(x[1] or '').strip()
                if tx:
                    raw_lines.append([round(float(x[0]), 2), tx])
        joined = ' '.join(x[1] for x in raw_lines)
        kana_cnt = len(_JA_KANA_RE.findall(joined))
        han_cnt = len(re.findall(r'[\u4e00-\u9fff]', joined))
        raw_lang = str(d.get('lang') or '').lower()
        if lang_force_s:
            eff_lang = lang_force_s
        elif kana_cnt >= 3 and (raw_lang == 'ja' or kana_cnt >= 6):
            eff_lang = 'ja'
        else:
            eff_lang = raw_lang or ('zh' if han_cnt >= 3 else '')
        sample_text = joined[:220]
        out = {
            'ok': True, 'lang': eff_lang, 'raw_lang': raw_lang, 'kana_cnt': kana_cnt, 'han_cnt': han_cnt,
            'sample_text': sample_text, 'lines': raw_lines, 'ts': time.time(),
            'max_sec': max_sec_i, 'decoded_sec': round(max_sec_i, 1), 'lang_force': lang_force_s,
            'device': d.get('device') or '', 'compute': d.get('compute') or '',
            'took': d.get('took'), 'wall_took': round(float(d.get('took') or 0), 2),
        }
        try:
            tmp_w = cp + '.tmp.%d' % os.getpid()
            with open(tmp_w, 'w', encoding='utf-8') as wf:
                json.dump(out, wf, ensure_ascii=False)
            os.replace(tmp_w, cp)
        except Exception:
            pass
        return out


# ----------------------------------------------------------------------------
# 日语假名规范化相似度 + LRC 原文整体偏移/缩放拟合
# ----------------------------------------------------------------------------
def _ja_norm_txt(s):
    s = unicodedata.normalize('NFKC', str(s or ''))
    try:
        t2s = _s2t_maps()[1]
    except Exception:
        t2s = {}
    out = []
    for ch in s:
        o = ord(ch)
        if 0x30A1 <= o <= 0x30F6:
            ch = chr(o - 0x60)
        if ch.isalnum():
            ch = ch.lower()
            out.append(t2s.get(ch, ch))
    return ''.join(out)


def _ja_sim(a, b):
    na, nb = _ja_norm_txt(a), _ja_norm_txt(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if len(na) >= 3 and na in nb:
        return min(0.96, 0.82 + 0.12 * len(na) / len(nb))
    if len(nb) >= 3 and nb in na:
        return min(0.96, 0.82 + 0.12 * len(nb) / len(na))
    r1 = difflib.SequenceMatcher(None, na, nb, autojunk=False).ratio()
    ta = set(na[i:i + 2] for i in range(len(na) - 1)) or {na}
    tb = set(nb[i:i + 2] for i in range(len(nb) - 1)) or {nb}
    inter = len(ta & tb)
    dice = 2.0 * inter / max(1, len(ta) + len(tb))
    return max(r1, dice)


def _is_credit_any(s):
    st = str(s or '').strip()
    if not st:
        return True
    if _lw_is_credit_line(st) or _CREDIT_LINE_RE.match(st):
        return True
    try:
        import phonetics as phmod
        if phmod.is_credit_line(st):
            return True
    except Exception:
        pass
    return bool(re.search(r'字幕\s*by|字幕由|仅供学习交流', st, re.I))


def _lrc_kana_stats(lines):
    non_c = [str(x[1] or '').strip() for x in (lines or []) if isinstance(x, (list, tuple)) and len(x) > 1 and not _is_credit_any(x[1])]
    kana_lines = sum(1 for t in non_c if _JA_KANA_RE.search(t))
    kana_chars = sum(len(_JA_KANA_RE.findall(t)) for t in non_c)
    han_chars = sum(len(re.findall(r'[\u4e00-\u9fff]', t)) for t in non_c)
    return {'n': len(non_c), 'kana_lines': kana_lines, 'kana_chars': kana_chars, 'han_chars': han_chars}


def _clean_lrc_verbatim(lines):
    """去掉信用/元信息行，保留 LRC 原文行文本不变，按时间排序。"""
    out = []
    for x in lines or []:
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        txt = str(x[1] or '').strip()
        if not txt or _is_credit_any(txt) or _MUSIC_ONLY_RE.match(txt):
            continue
        try:
            t = float(x[0])
        except Exception:
            continue
        if len(_ja_norm_txt(txt)) < 2:
            continue
        out.append([round(max(0.0, t), 2), txt])
    out.sort(key=lambda z: z[0])
    return out


def _fit_lrc_to_asr(lrc_lines, asr_lines, dur, allow_scale=True):
    """把原版 LRC 通过整体偏移/必要时均匀缩放到 ASR 行时间轴（绝不修改 LRC 文字）。
    返回 (offset, scale, info)。info 含 verified、total_asr、verify_ratio、distinct_l、score。"""
    L = []
    for x in lrc_lines or []:
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        txt = str(x[1] or '').strip()
        if not txt or _is_credit_any(txt) or _MUSIC_ONLY_RE.match(txt):
            continue
        nt = _ja_norm_txt(txt)
        if len(nt) < 2:
            continue
        try:
            L.append((float(x[0]), txt, nt))
        except Exception:
            continue
    L.sort(key=lambda z: z[0])
    A = []
    for x in asr_lines or []:
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        txt = str(x[1] or '').strip()
        if not txt or _is_credit_any(txt) or _MUSIC_ONLY_RE.match(txt):
            continue
        nt = _ja_norm_txt(txt)
        if len(nt) < 2:
            continue
        try:
            A.append((float(x[0]), txt, nt))
        except Exception:
            continue
    if len(L) < 3 or len(A) < 2:
        return 0.0, 1.0, {'verified': 0, 'total_asr': len(A), 'verify_ratio': 0.0, 'distinct_l': 0, 'score': 0.0}
    if len(A) > 90:
        step = len(A) / 90.0
        A = [A[int(i * step)] for i in range(90)]

    l_times = [x[0] for x in L]
    sims = [[_ja_sim(a[2], l[2]) for l in L] for a in A]
    votes = {}
    max_d = max(90.0, float(dur or 180.0) * 0.55)
    for ai, a in enumerate(A):
        for li, l in enumerate(L):
            s = sims[ai][li]
            if s >= 0.30:
                d = a[0] - l[0]
                if abs(d) <= max_d:
                    b = int(round(d / 2.0))
                    votes[b] = votes.get(b, 0.0) + s
    if not votes:
        return 0.0, 1.0, {'verified': 0, 'total_asr': len(A), 'verify_ratio': 0.0, 'distinct_l': 0, 'score': 0.0}
    ranked_b = sorted(votes.items(), key=lambda kv: -(kv[1] + 0.5 * votes.get(kv[0] - 1, 0) + 0.5 * votes.get(kv[0] + 1, 0)))
    centers = []
    for b, _w in ranked_b:
        dc = b * 2.0
        if all(abs(dc - c) >= 3.0 for c in centers):
            centers.append(dc)
        if len(centers) >= 5:
            break

    def eval_ds(scale, ds):
        best = None
        for d in ds:
            verified = 0
            sc_sum = 0.0
            l_set = set()
            pairs = []
            for ai, a in enumerate(A):
                ta = a[0]
                l_ta = (ta - d) / scale
                lo_i = _bisect.bisect_left(l_times, l_ta - 4.2 / scale - 0.5)
                hi_i = _bisect.bisect_right(l_times, l_ta + 4.2 / scale)
                cand_idx = list(range(lo_i, hi_i))
                cur_li = _bisect.bisect_right(l_times, l_ta + 0.4 / scale) - 1
                if cur_li >= 0 and cur_li not in cand_idx:
                    nxt_t = L[cur_li + 1][0] if cur_li + 1 < len(L) else L[cur_li][0] + 12.0
                    if nxt_t * scale + d >= ta - 0.4 and ta - (L[cur_li][0] * scale + d) <= 16.0:
                        cand_idx.append(cur_li)
                best_val = -999.0
                best_li = -1
                for li in cand_idx:
                    s = sims[ai][li]
                    if len(a[2]) <= 4:
                        ok_t = (a[2] in L[li][2]) and s >= 0.40
                    else:
                        ok_t = s >= 0.32
                    if not ok_t:
                        continue
                    tm = L[li][0] * scale + d
                    diff = ta - tm
                    if abs(diff) <= 3.0:
                        resid = abs(diff)
                    else:
                        pos = L[li][2].find(a[2])
                        frac = (pos / float(max(1, len(L[li][2])))) if pos >= 0 else 0.4
                        est_t = tm + frac * min(8.0, max(2.0, len(L[li][2]) * 0.32))
                        resid = min(8.0, abs(est_t - ta))
                    val = s - 0.25 * min(6.0, resid)
                    if val > best_val:
                        best_val = val
                        best_li = li
                if best_li >= 0:
                    verified += 1
                    sc_sum += best_val
                    l_set.add(best_li)
                    pairs.append((L[best_li][0], ta))
            key = (verified, round(sc_sum, 3))
            if best is None or key > best[0]:
                best = (key, d, len(l_set), pairs)
        return best

    cands_d = []
    for c in centers:
        cands_d.extend(c + k * 0.25 for k in range(-24, 25))
    b0 = eval_ds(1.0, cands_d)
    if not b0:
        return 0.0, 1.0, {'verified': 0, 'total_asr': len(A), 'verify_ratio': 0.0, 'distinct_l': 0, 'score': 0.0}
    best_scale, best_d, best_info = 1.0, b0[1], b0
    if allow_scale and len(b0[3]) >= 5:
        tl_span = b0[3][-1][0] - b0[3][0][0]
        if tl_span >= 40:
            n = len(b0[3])
            mx = sum(p[0] for p in b0[3]) / n
            my = sum(p[1] for p in b0[3]) / n
            den = sum((p[0] - mx) ** 2 for p in b0[3])
            if den > 1:
                a = sum((p[0] - mx) * (p[1] - my) for p in b0[3]) / den
                if 0.92 <= a <= 1.08 and abs(a - 1.0) >= 0.008:
                    b_lin = my - a * mx
                    b_sc = eval_ds(a, [b_lin + k * 0.2 for k in range(-15, 16)])
                    if b_sc and b_sc[0] >= b0[0]:
                        best_scale, best_d, best_info = a, b_sc[1], b_sc
    vr = best_info[0][0] / float(max(1, len(A)))
    return round(best_d, 2), round(best_scale, 4), {
        'verified': best_info[0][0], 'total_asr': len(A), 'verify_ratio': round(vr, 3),
        'distinct_l': best_info[2], 'score': round(best_info[0][1], 2),
    }


# ----------------------------------------------------------------------------
# 原曲信息线索（简介 BGM 署名 / Shazam 识别结果）与日语原曲恢复
# ----------------------------------------------------------------------------
def _read_songid_hint(key):
    try:
        p = os.path.join(LYRIC_DIR, _safe_key(key) + '.songid.json')
        if os.path.isfile(p):
            with open(p, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if d.get('ok') and d.get('matched') and d.get('title'):
                return d
    except Exception:
        pass
    return None


def _bgm_hints(item):
    """从视频简介提取 BGM/音乐名/音乐人/歌手等署名线索，返回 (name, artist, search_queries)。"""
    desc = str(item.get('desc') or '')
    name = ''
    artist = ''
    for pat in (r'音乐名\s*[:：]\s*([^\n\r]+)', r'曲名\s*[:：]\s*([^\n\r]+)', r'歌曲名\s*[:：]\s*([^\n\r]+)',
                r'BGM\s*[:：]\s*([^\n\r]+)', r'原曲\s*[:：]\s*([^\n\r]+)', r'曲目\s*[:：]\s*([^\n\r]+)',
                r'歌曲\s*[:：]\s*([^\n\r]+)'):
        m = re.search(pat, desc, re.I)
        if m:
            v = m.group(1).strip()
            v = re.sub(r'^[:：\s]+', '', v)
            if v and not re.match(r'^(?:无|纯音乐|见评论)', v) and len(v) <= 60:
                name = v
                break
    if not name:
        m = re.search(r'[◆◇●*#]?\s*BGM[^\n\r]*\n\s*([^\n\r:：]{2,45})\s*\n\s*([^\n\r]{1,40})', desc, re.I)
        if m:
            name = m.group(1).strip()
            artist = m.group(2).strip()
    if not artist:
        for pat in (r'音乐人\s*[:：]\s*([^\n\r]+)', r'歌手\s*[:：]\s*([^\n\r]+)', r'演唱\s*[:：]\s*([^\n\r]+)', r'原唱\s*[:：]\s*([^\n\r]+)'):
            m = re.search(pat, desc)
            if m:
                v = m.group(1).strip()
                if v and len(v) <= 40:
                    artist = v
                    break
    name = re.sub(r'\s*[\(（][^\)）]*(?:cover|翻唱)[^\)）]*[\)）]\s*$', '', name, flags=re.I).strip()
    queries = []
    try:
        t2s = _s2t_maps()[1]
        s_name = ''.join(t2s.get(c, c) for c in name)
        s_artist = ''.join(t2s.get(c, c) for c in artist)
    except Exception:
        s_name, s_artist = name, artist
    for q in ([name + ' ' + artist, name, s_name + ' ' + s_artist if s_name != name else '', s_name] if name else []):
        q = q.strip()
        if q and q not in queries:
            queries.append(q)
    return name, artist, queries


def _local_tags_only(item):
    """只读内存已缓存的标签或 item 自带 tags，不额外发起 B 站标签网络请求（保证缓存命中秒回）。"""
    t0 = item.get('tags')
    if isinstance(t0, (list, tuple)) and t0:
        return [str(x) for x in t0[:15] if x]
    bvid = str(item.get('bvid') or '')
    try:
        with _TAG_LOCK:
            ent = _TAG_CACHE.get(bvid)
            if ent:
                return list(ent[1] or [])
    except Exception:
        pass
    return []


def _has_strong_ja_item_hint(item):
    """不跑识别仅凭标题/简介/标签判断视频高度疑似日语歌（用于 force=True 时避免先花十几秒匹配中文错歌）。"""
    title = str(item.get('title') or '')
    desc = str(item.get('desc') or '')
    if _JA_KANA_RE.search(title):
        return True
    if re.search(r'MIKUMIKUDANCE|◆Motion|◆Model|◆MME|(?:^|[\s【\[])MMD(?:$|[\s】\]])', desc + '\n' + title, re.I):
        return True
    if re.search(r'本家\s*[:：]\s*(?:sm\d+|BV[0-9A-Za-z]+|av\d+|https?://)', desc):
        return True
    b_name, b_artist, _ = _bgm_hints(item)
    if b_name and (_JA_KANA_RE.search(b_name) or _JA_KANA_RE.search(b_artist)):
        return True
    tags = _local_tags_only(item)
    if re.search(r'手书|手描', desc + ' ' + ' '.join(tags[:6])):
        return True
    sid = _read_songid_hint(item.get('key') or item.get('bvid') or '')
    if sid and (_JA_KANA_RE.search(str(sid.get('title') or '')) or _JA_KANA_RE.search(str(sid.get('artist') or ''))):
        return True
    return False


def _need_lang_check(item, res, q='', allow_net=False):
    """判断候选歌词（特别是纯中文 LRC）是否疑似语种错配，需要跑一次 32 秒语种探测。仅做轻量判断。"""
    if not item or not res or not res.get('lines'):
        return False
    src = str(res.get('source') or '')
    title = str(item.get('title') or '')
    desc = str(item.get('desc') or '')
    st = _lrc_kana_stats(res['lines'])
    if st['kana_lines'] >= 2 and st['kana_chars'] >= 6:
        return False   # 候选本身已经是日语假名歌词，不是「日语歌配纯中文词」
    is_pure_zh_lrc = st['han_chars'] >= 15 and st['kana_chars'] < 4
    is_zh_asr_like = src in ('asr', 'bcut', 'bilibili', 'bitran', 'asr_local') and st['kana_lines'] == 0 and st['han_chars'] >= 10
    if not (is_pure_zh_lrc or is_zh_asr_like):
        return False
    # 1) 标题含日语假名
    if _JA_KANA_RE.search(title):
        return True
    # 2) MMD / 手书 / 本家 / 原曲署名信号
    if re.search(r'MIKUMIKUDANCE|◆Motion|◆Model|◆MME', desc, re.I):
        return True
    if re.search(r'(?:^|[\s【\[（(])MMD(?:$|[\s】\]）)])', title, re.I):
        return True
    tags = _local_tags_only(item)
    if allow_net and not tags:
        try:
            tags = _video_tags(item) or []
        except Exception:
            tags = []
    tag_blob = ' '.join(str(t) for t in tags[:12])
    if re.search(r'MMD', tag_blob, re.I) and is_pure_zh_lrc:
        return True
    if re.search(r'手书|手描', tag_blob) or re.search(r'手书|手描', title):
        return True
    if re.search(r'本家\s*[:：]\s*(?:sm\d+|BV[0-9A-Za-z]+|av\d+|https?://)', desc):
        return True
    # 简介 BGM 署名与匹配到的曲库歌名不一致
    b_name, b_artist, _ = _bgm_hints(item)
    if b_name and is_pure_zh_lrc:
        m_txt = str(res.get('match') or '')
        if _text_sim(b_name, m_txt) < 0.25 and (_JA_KANA_RE.search(b_name) or _JA_KANA_RE.search(b_artist) or _JA_KANA_RE.search(desc)):
            return True
    # 3) 标题含翻唱/cover/歌枠，但匹配歌手与标题/UP主无关
    if re.search(r'翻唱|歌枠|cover', title, re.I) and is_pure_zh_lrc:
        m_txt = str(res.get('match') or '')
        artist_part = m_txt.split(' - ', 1)[1] if ' - ' in m_txt else ''
        a_toks = [t for t in re.split(r'[/、,，\s]+', artist_part) if len(_norm(t)) >= 2]
        t_up_n = _norm(title + ' ' + str(item.get('upper') or ''))
        if a_toks and not any(_norm(t) in t_up_n for t in a_toks):
            return True
    # 4) 命中曲库用的 query 是角色名标签而非标题里的歌名（如《璃月女团》匹配到标签「北斗」的中文歌）
    if is_pure_zh_lrc and src in ('netease', 'kugou', 'kuwo', 'migu', 'lrclib'):
        q_used = str(res.get('query') or '').strip()
        m_title = str(res.get('match') or '').split(' - ')[0].strip()
        title_n = _norm(title)
        qn = _norm(q_used)
        mn = _norm(_song_base_name(m_title))
        if qn and mn and qn not in title_n and mn not in title_n and len(mn) <= 4:
            return True
        # 5) B站字幕与候选 LRC 文本相似度极低（仅在候选分不高且允许联网时检查）
        if allow_net and float(res.get('score') or 0) < 65.0 and not is_zh_asr_like:
            try:
                sub = _fetch_bili_subtitle(item, 'orig')
                sl = (sub or {}).get('lines') or []
                if len(sl) >= 4:
                    sims = []
                    l_arr = [(float(x[0]), str(x[1])) for x in res['lines'][:60] if x]
                    for sx in sl[:25]:
                        st0 = float(sx[0])
                        near = [lt for lt, lx in l_arr if abs(lt - st0) <= 4.0]
                        if near:
                            sims.append(max(_text_sim(str(sx[1]), lx) for lt, lx in l_arr if abs(lt - st0) <= 4.0))
                    if sims and (sum(sims) / len(sims)) < 0.10:
                        return True
            except Exception:
                pass
    return False


def _probe_snippets(asr_lines, limit=4):
    """从识别片段里挑含假名较多、长度适中的句子作为搜原曲片段，去掉首尾语气词与标点。"""
    cands = []
    for idx, x in enumerate(asr_lines or []):
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        tx = str(x[1] or '').strip()
        kana_n = len(_JA_KANA_RE.findall(tx))
        if kana_n < 3:
            continue
        sn = re.sub(r'^(?:ねえ|ねぇ|ああ+|あー+|うーん|えー+|はい|おー+|まあ|さあ|もう|あの)\s*[、,，.。\s]+\s*', '', tx)
        sn = re.sub(r'\s+', ' ', sn).strip(' 　,，.。、!！?？~〜…♪')
        nrm = _ja_norm_txt(sn)
        if len(nrm) < 5:
            continue
        sc = kana_n + min(12, len(nrm) * 0.4)
        t0 = float(x[0] or 0)
        cands.append((sc, t0, sn, nrm))
    cands.sort(key=lambda z: -z[0])
    picked = []
    for sc, t0, sn, nrm in cands:
        if all(abs(t0 - p[1]) >= 2.5 and _ja_sim(sn, p[2]) < 0.72 for p in picked):
            picked.append((sc, t0, sn, nrm))
        if len(picked) >= limit:
            break
    return [p[2] for p in picked]


def _search_ja_candidate_songs(item, probe, fit_asr_lines, bgm_qs, sid_qs, queries):
    """汇总多种渠道搜到的网易云候选曲：简介 BGM / Shazam / 歌词正文搜索 stype=1006 / 片段前10字搜索。
    返回 [(priority, song_dict, tag), ...] 按优先级排序去重。"""
    pool = {}

    def _add(songs, prio, tag):
        for rk, s in enumerate(songs or []):
            sid = (s or {}).get('id')
            if not sid:
                continue
            key = str(sid)
            p = prio - rk * 0.35
            if key not in pool or p > pool[key][0]:
                pool[key] = (p, s, tag)

    for q in bgm_qs[:3]:
        try:
            _add(ne_search(q, limit=10, stype=1), 130.0, 'bgm')
        except Exception:
            pass
    for q in sid_qs[:2]:
        try:
            _add(ne_search(q, limit=10, stype=1), 120.0, 'songid')
        except Exception:
            pass

    snippets = _probe_snippets(probe.get('lines') if probe else [], limit=3)
    for x in (fit_asr_lines or [])[4:]:
        if len(snippets) >= 5:
            break
        tx = str(x[1] or '') if isinstance(x, (list, tuple)) and len(x) > 1 else ''
        if len(_JA_KANA_RE.findall(tx)) >= 5 and all(_ja_sim(tx, s) < 0.5 for s in snippets):
            snippets.append(tx.strip()[:24])
    for sn in snippets[:5]:
        sn_clean = re.sub(r'[^\w\u3040-\u30ff\u4e00-\u9fff\s]', '', sn).strip()
        if len(_ja_norm_txt(sn_clean)) < 4:
            continue
        try:
            _add(ne_search(sn_clean, limit=8, stype=1006), 110.0, 'lyric1006')
        except Exception:
            pass
        head10 = re.sub(r'\s+', '', sn_clean)[:10] or sn_clean[:10]
        if head10:
            try:
                _add(ne_search(head10, limit=8, stype=1006), 98.0, 'lyric_head')
            except Exception:
                pass
            try:
                _add(ne_search(sn_clean[:10], limit=8), 80.0, 'song_head')
            except Exception:
                pass

    # 兜底：标题/查询词里的日文歌名直接搜（如唢呐版【アイドル】）
    for q in (queries or [])[:2]:
        if _JA_KANA_RE.search(str(q or '')):
            try:
                _add(ne_search(str(q), limit=8, stype=1), 70.0, 'query_ja')
            except Exception:
                pass

    arr = sorted(pool.values(), key=lambda z: -z[0])
    return arr


def _prior_bonus_for_song(song, bgm_name, bgm_artist, sid_hint, queries):
    """仅作微小决胜加分的标题/歌手线索分（不压过人声时间轴验证率）。"""
    name = str(song.get('name') or '')
    arts = ' '.join(str(a.get('name') or '') for a in (song.get('artists') or []) if isinstance(a, dict))
    alia = ' '.join(str(x) for x in (song.get('tns') or song.get('alia') or []) if x)
    bonus = 0.0
    for ref_n, ref_a, w in ((bgm_name, bgm_artist, 8.0), (str((sid_hint or {}).get('title') or ''),
                                                        str((sid_hint or {}).get('artist') or ''), 7.0)):
        if ref_n:
            sim = max(_sim_ratio(_norm(name), _norm(ref_n)), _sim_ratio(_norm(alia), _norm(ref_n)))
            if sim >= 0.5:
                bonus += w * min(1.5, sim)
            elif ref_n in name or name in ref_n:
                bonus += w * 0.7
        if ref_a:
            for a1 in re.split(r'[/、,，\s]+', ref_a):
                a1n = _norm(a1)
                if len(a1n) >= 2 and a1n in _norm(arts):
                    bonus += w * 0.65
                    break
    return bonus


def _build_shifted_lrc_lines(lrc_lines, offset, scale, dur):
    """按 t_new = t_lrc * scale + offset 平移原 LRC 时间，文本原样保留。"""
    out = []
    for t, txt in lrc_lines:
        nt = float(t) * float(scale) + float(offset)
        if nt < -0.8:
            continue
        if dur and dur > 0 and nt > dur - 0.25:
            continue
        t_c = round(max(0.0, nt), 2)
        if out and t_c < out[-1][0] + 0.12:
            t_c = round(out[-1][0] + 0.15, 2)
            if dur and dur > 0 and t_c > dur - 0.2:
                continue
        out.append([t_c, txt])
    return out


def _recover_japanese_lyrics(item, probe=None, fit_asr=None, q=''):
    """确认音频为日语后，优先搜原版日语 LRC 并整体偏移/缩放套用原文；找不到再用强制日语本地 ASR 兜底。
    返回可直接写入正式缓存的歌词 dict，或 None。
    """
    key = item.get('key') or item.get('bvid') or ''
    dur = _it_dur(item)
    if probe is None:
        probe = _quick_lang_probe(item, max_sec=32)

    # 全曲日语识别（带 chars，GPU 很快且有缓存），用于全曲多锚点验证偏移并生成罗马音
    if fit_asr is None:
        try:
            fit_asr = _fast_local_asr(item, lang='ja', manual=False)
        except Exception as e:
            app.log('fast local asr ja err:', repr(e)[:100])
            fit_asr = None
    fit_lines = []
    if fit_asr and fit_asr.get('ok') and len(fit_asr.get('lines') or []) >= 4:
        fit_lines = fit_asr['lines']
    elif probe and probe.get('lines'):
        fit_lines = probe['lines']

    bgm_name, bgm_artist, bgm_qs = _bgm_hints(item)
    sid_hint = _read_songid_hint(key)
    sid_qs = []
    if sid_hint:
        st = str(sid_hint.get('title') or '').strip()
        sa = str(sid_hint.get('artist') or '').strip()
        if st:
            sid_qs = [(st + ' ' + sa).strip(), st]
    queries = _queries_for(item, q)

    cand_songs = _search_ja_candidate_songs(item, probe, fit_lines, bgm_qs, sid_qs, queries)
    # 限制拉取 LRC 的数量（前 26 个高分候选），并发拉取 LRC 正文
    top_songs = cand_songs[:26]
    lrc_map = {}

    def _fetch_one(entry):
        p, song, tag = entry
        sid = str(song.get('id'))
        try:
            txt = ne_lyric(sid)
            ls = _clean_lrc_verbatim(parse_lrc(txt))
            return sid, (txt, ls)
        except Exception:
            return sid, ('', [])

    if top_songs:
        ex = ThreadPoolExecutor(max_workers=5)
        try:
            for sid, val in ex.map(_fetch_one, top_songs):
                lrc_map[sid] = val
        finally:
            ex.shutdown(wait=False)

    evaluated = []
    for prio, song, tag in top_songs:
        sid = str(song.get('id'))
        _txt, ls = lrc_map.get(sid, ('', []))
        if len(ls) < 6:
            continue
        kst = _lrc_kana_stats(ls)
        if kst['kana_lines'] < 3 or kst['kana_chars'] < 15:
            continue
        offset, scale, info = _fit_lrc_to_asr(ls, fit_lines, dur)
        using_full = len(fit_lines) >= 8 and fit_asr and fit_asr.get('ok')
        if using_full:
            pass_ok = (info['verified'] >= max(4, int(info['total_asr'] * 0.20))
                       and info['verify_ratio'] >= 0.24 and info['distinct_l'] >= 4)
        else:
            pass_ok = info['verified'] >= 2 and info['verify_ratio'] >= 0.35 and info['distinct_l'] >= 2
        pb = _prior_bonus_for_song(song, bgm_name, bgm_artist, sid_hint, queries)
        rank = info['verify_ratio'] * 120.0 + min(30.0, info['verified'] * 1.2) + info['score'] * 0.9 + pb + min(10.0, prio * 0.05)
        evaluated.append((pass_ok, rank, song, ls, offset, scale, info))

    evaluated.sort(key=lambda z: (1 if z[0] else 0, z[1]), reverse=True)
    for pass_ok, rank, song, ls, offset, scale, info in evaluated[:8]:
        if not pass_ok:
            continue
        mapped = _build_shifted_lrc_lines(ls, offset, scale, dur)
        ok_v, why = _validate_lines(mapped, dur, True)
        if not ok_v and len(mapped) >= 6 and dur and dur > 0:
            # 片段版/半曲版允许末行覆盖略松但仍要求大部分行落在音频内
            ts = [x[0] for x in mapped]
            inside = sum(1 for t in ts if -1.0 <= t <= dur + 1.0) / float(len(ts))
            if inside >= 0.85 and ts[0] <= dur * 0.35 and (ts[-1] - ts[0]) >= dur * 0.30:
                ok_v = True
                why = ''
        if not ok_v:
            app.log('ja lrc mapped rejected by validate:', song.get('id'), why)
            continue
        arts = ' / '.join(str(a.get('name') or '') for a in (song.get('artists') or []) if isinstance(a, dict) and a.get('name'))
        match_str = str(song.get('name') or '') + ((' - ' + arts) if arts else '')
        note = '识别为日语原曲，已套用原版日语歌词并整体对轴'
        res = {
            'ok': True, 'source': 'netease', 'source_name': '网易云音乐',
            'match': match_str, 'song_id': song.get('id'),
            'has_time': True, 'lines': mapped, 'time_ok': True,
            'linewise_aligned': True, 'linewise_pending': False,
            'ja_matched': True, 'lang_checked': True,
            'lang_note': note, 'align_note': note + '（整体偏移 %+0.2fs）' % offset,
            'auto_offset': round(offset, 2),
            'ja_fit': {'offset': round(offset, 2), 'scale': round(scale, 4),
                       'verified': info['verified'], 'total_asr': info['total_asr'],
                       'verify_ratio': info['verify_ratio']},
        }
        return res

    # 未搜到可套用的原曲日语 LRC：退而用强制日语识别的逐句日文行（附罗马音注音）
    if fit_asr and fit_asr.get('ok') and fit_asr.get('lines'):
        ja_lines = _asr_lines_to_lyrics(fit_asr['lines'], dur, lang='ja')
        if len(ja_lines) >= 3 and _lrc_kana_stats(ja_lines)['kana_lines'] >= 2:
            return {
                'ok': True, 'source': 'asr_local', 'source_name': '本机AI原声识别',
                'match': '本地日语模型原声识别', 'has_time': True, 'lines': ja_lines,
                'time_ok': True, 'linewise_aligned': True, 'linewise_pending': False,
                'ja_asr': True, 'lang_checked': True,
                'lang_note': '识别为日语歌曲，未匹配到原曲 LRC，已用日语原声识别生成歌词并附罗马音',
                'align_note': '日语原声识别时间轴（未匹配到曲库 LRC，点击「换源」可手动选词）',
            }
    return None


def _asr_lines_to_lyrics(raw_lines, dur, lang=None):
    """把本机 ASR 原始行清洗成可展示、带时间轴的歌词行（去信用行/音乐占位/幻听重复，保序）。"""
    cleaned = _clean_asr_lines(raw_lines or [])
    out = []
    prev_t = -10.0
    lang_l = (lang or '').lower()
    for x in cleaned:
        t0 = round(float(x[0]), 2)
        t1 = round(float(x[2]), 2) if len(x) > 2 and x[2] else 0.0
        txt = str(x[1] or '').strip()
        if _is_credit_any(txt):
            continue
        if re.fullmatch(r'(?:[.\s。、…~～\-—_*])+', txt):
            continue
        # 长串无意义省略号折叠
        txt = re.sub(r'。{3,}', '…', txt)
        txt = re.sub(r'\.{4,}', '…', txt)
        if lang_l == 'ja':
            kana_n = len(_JA_KANA_RE.findall(txt))
            han_n = len(re.findall(r'[\u4e00-\u9fff]', txt))
            if kana_n < 2 and han_n < 2:
                continue
        if out and _ja_norm_txt(txt) and _ja_norm_txt(txt) == _ja_norm_txt(out[-1][1]):
            continue
        if t0 < prev_t + 0.12:
            t0 = round(prev_t + 0.2, 2)
        if dur and dur > 0 and t0 > dur - 0.05:
            continue
        if t1 and t1 <= t0 + 0.05:
            t1 = round(t0 + 1.5, 2)
        item_l = [round(max(0.0, t0), 2), txt, t1] if t1 else [round(max(0.0, t0), 2), txt]
        out.append(item_l)
        prev_t = t0
    if _is_degenerate_asr_lines(out):
        # 过滤掉与高频重复句完全相同的幻听行，保留不重复内容
        from collections import Counter
        cnt = Counter(_ja_norm_txt(x[1]) for x in out)
        filtered = [x for x in out if cnt[_ja_norm_txt(x[1])] <= 2]
        if len(filtered) >= 3:
            out = filtered
    return out


def _asr_lyric_result(item, asr_res, lang_note='', lang_lbl=''):
    key = item.get('key') or item.get('bvid') or ''
    dur = _it_dur(item)
    lg = lang_lbl or (asr_res or {}).get('lang') or ''
    lines = _asr_lines_to_lyrics((asr_res or {}).get('lines') or [], dur, lang=lg)
    return {
        'ok': True, 'source': 'asr_local', 'source_name': '本机AI原声识别',
        'match': '本机GPU全曲识别' + (('（' + lg + '）' if lg else '')),
        'has_time': True, 'lines': lines, 'time_ok': True,
        'asr_lang': lg, 'lang_checked': True if lg == 'ja' else bool(lang_lbl),
        'lang_note': lang_note or '曲库未找到匹配歌词，已用本机 GPU 原声识别生成带时间轴歌词',
        'align_note': '本机 GPU 原声识别逐句时间轴（约覆盖全曲 %.0f 秒）' % (float((asr_res or {}).get('dur') or 0)),
        'asr_device': (asr_res or {}).get('device') or '',
        'linewise_aligned': True, 'linewise_pending': False,
    }


# ----------------------------------------------------------------------------
# 对轴与逐句打轴公共实现
# ----------------------------------------------------------------------------
_LRC_SRC_SET = ('netease', 'kugou', 'kuwo', 'migu', 'lrclib')


def _try_linewise_on_lines(cur_lines, item, dur, chars_ready=False, allow_multi=True):
    if not cur_lines or len(cur_lines) < 5 or not dur:
        return None, '', {'applied': False}
    lock_wait = 1 if chars_ready else 90
    try:
        nl, note, info = _align_lines_linewise(cur_lines, item, dur, allow_run=True,
                                               lock_wait=lock_wait, allow_multi=allow_multi)
    except Exception as e:
        app.log('linewise align err:', repr(e)[:100])
        return None, str(e)[:80], {'applied': False}
    return nl, note, info or {'applied': False}


def _linewise_quality_ok(nl, info, base_n):
    if not nl or not info or not info.get('applied'):
        return False
    kept = len(nl)
    anchors = int(info.get('anchors') or 0)
    mean_sim = float(info.get('mean_sim') or 0)
    if kept < 6 or anchors < 4:
        return False
    # 原词应大部分保留，防止把无关中文词强行凑出少量锚点
    if kept < max(6, int(min(base_n, 30) * 0.35)):
        return False
    return mean_sim >= 0.46 or bool(info.get('linewise_merged'))


def _align_or_rebuild_impl(item, mode='align', src='auto', q='', lang=None, rebuild=False):
    key = item.get('key') or item.get('bvid') or ''
    name = str(item.get('title') or key)
    dur = _it_dur(item)
    lang_req = str(lang or '').strip().lower()
    if lang_req in ('auto', 'none', 'null'):
        lang_req = ''
    t0 = time.time()
    _job_set(key, name=name, stage='读取当前歌词', pct=1, done=False, error='',
             mode=('逐句打轴' if mode == 'linewise' else '自动对轴'))
    try:
        cur = None
        if not q and not rebuild:
            cur = _read_cache(key)
        if cur and not cur.get('ok'):
            cur = None

        # 先跑一次快速全曲 ASR 拿到 chars（含进度轮询），后续 _lw_get_chars 直接命中缓存
        _job_set(key, name=name, stage=('本地GPU人声时间戳识别' if _has_cuda_ok() else '本地CPU人声时间戳识别'), pct=3, done=False)
        asr_res = _fast_local_asr(item, lang=(lang_req or None), rebuild=bool(rebuild), manual=True)
        chars_ready = bool(asr_res.get('ok') and len(asr_res.get('chars') or []) >= 30)
        asr_clean = _asr_lines_to_lyrics((asr_res or {}).get('lines') or [], dur, lang=(lang_req or None))
        asr_eff_lang = lang_req or str((asr_res or {}).get('lang') or '')
        asr_langs = (asr_res or {}).get('langs') or []
        ja_dominant = bool(lang_req == 'ja') or (not lang_req and asr_eff_lang == 'ja' and sum(1 for l in asr_langs if l == 'ja') >= max(1, int(len(asr_langs) * 0.5)))

        # 若缓存本身是错配的中文 LRC（日文音频），先走原版日语恢复
        if lang_req == 'ja' or ja_dominant:
            # 指定了 lang='ja' 且当前已是日语 LRC：文本合理则优先逐句对齐套时间，否则原版偏移套用
            if lang_req == 'ja' and cur and cur.get('lines') and not cur.get('ja_matched') and not rebuild:
                kst = _lrc_kana_stats(cur['lines'])
                if kst['kana_lines'] >= 3:
                    _job_set(key, name=name, stage='原曲歌词逐句对齐中', pct=88, done=False)
                    nl, note, info = _try_linewise_on_lines(cur['lines'], item, dur, chars_ready=chars_ready, allow_multi=False)
                    if _linewise_quality_ok(nl, info, len(cur['lines'])):
                        out = dict(cur)
                        out.update({
                            'lines': nl, 'linewise_aligned': True, 'linewise_info': info,
                            'linewise_ts': time.time(), 'align_note': note, 'manual_aligned': True,
                            'lyric_ver': LYRIC_CACHE_VER, 'key': key, 'time_ok': True, 'cached': False, 'ok': True,
                        })
                        _job_set(key, name=name, stage='对轴完成', pct=100, done=True, error='')
                        return _finalize_and_cache(key, out, dur)

            # 若指定 lang='ja' 且当前是日文本机 ASR 且 rebuild=False 且非 linewise 强制：可直接重拟合或对齐
            probe = None
            if not lang_req:
                # 只在未强制语种且人声判定日语时做一次探测（有缓存直接读）
                try:
                    probe = _quick_lang_probe(item, max_sec=32)
                except Exception:
                    probe = None
            # 原曲日文 LRC 查找 + 整体偏移套用（保留原文）
            ja_lrc = None
            try:
                ja_lrc = _recover_japanese_lyrics(item, probe=probe, fit_asr=(asr_res if asr_res.get('ok') else None), q=q)
            except Exception as e:
                app.log('recover ja lyrics in align err:', repr(e)[:120])
            if ja_lrc and ja_lrc.get('lines'):
                ja_lrc.update({'lyric_ver': LYRIC_CACHE_VER, 'key': key, 'manual_aligned': True})
                if ja_lrc.get('source') != 'asr_local':
                    ja_lrc['linewise_aligned'] = True
                _job_set(key, name=name, stage='对轴完成', pct=100, done=True, error='')
                return _finalize_and_cache(key, ja_lrc, dur)

        # 非日语分支：有缓存原词且文本合理时走 _align_lines_linewise 逐句独立对齐
        prefer_lrc = None
        if cur and cur.get('lines') and cur.get('source') in _LRC_SRC_SET and not rebuild:
            prefer_lrc = cur
        elif not q and not rebuild and cur and cur.get('lines') and cur.get('source') not in ('asr_local', 'asr', 'instrumental'):
            # 用户手动选过候选等：如果文本与 ASR 有一定吻合也尝试逐句对齐
            ratio, _avg, _off = _asr_match_info(cur['lines'], [(float(x[0]), str(x[1])) for x in asr_clean])
            if ratio >= 0.2:
                prefer_lrc = cur

        # 若 rebuild=True 且当前缓存仍是 LRC（有原词），也用原词重对齐
        if prefer_lrc is None and rebuild and cur and cur.get('lines') and cur.get('source') in _LRC_SRC_SET:
            prefer_lrc = cur

        if prefer_lrc is not None:
            _job_set(key, name=name, stage='原词逐句人声对齐中', pct=86, done=False)
            nl, note, info = _try_linewise_on_lines(prefer_lrc['lines'], item, dur, chars_ready=chars_ready,
                                                   allow_multi=(mode == 'linewise'))
            if _linewise_quality_ok(nl, info, len(prefer_lrc['lines'])):
                out = dict(prefer_lrc)
                out.update({
                    'ok': True, 'lines': nl, 'linewise_aligned': True, 'linewise_pending': False,
                    'linewise_info': info, 'linewise_ts': time.time(), 'align_note': note,
                    'manual_aligned': True, 'lyric_ver': LYRIC_CACHE_VER, 'key': key,
                    'time_ok': bool(_validate_lines(nl, dur, True)[0]),
                })
                try:
                    import smart_lyric as _sm_lw
                    if _sm_lw.is_live_like(item, str(out.get('match') or '')):
                        out['live_detected'] = True
                        out['live_reanchored'] = True
                except Exception:
                    pass
                out.update(_lines_time_info(out, dur))
                out['cached'] = False
                out['took'] = round(time.time() - t0, 2)
                _job_set(key, name=name, stage='对轴完成', pct=100, done=True, error='')
                return _finalize_and_cache(key, out, dur)

        # 原词对不上 / 无原词 / 鬼畜词库无原词：尝试重新找匹配的 LRC 并核对文本
        _job_set(key, name=name, stage='检索匹配的原曲歌词', pct=88, done=False)
        orig_cands = []
        try:
            one = _lw_fetch_orig_lrc(item, q=q)
            if one:
                orig_cands.append(one)
        except Exception as e:
            app.log('fetch orig lrc in align err:', repr(e)[:80])
        for oc in orig_cands:
            ol = oc.get('lines') or []
            if not ol:
                continue
            ratio, avg, _ = _asr_match_info(ol, [(float(x[0]), str(x[1])) for x in asr_clean]) if asr_clean else (0, 0, None)
            # 有真实 ASR 文本时要求与歌词文本相符，防止鬼畜/翻唱套错词
            if asr_clean and len(asr_clean) >= 4 and ratio < 0.18 and avg < 0.12:
                continue
            nl, note, info = _try_linewise_on_lines(ol, item, dur, chars_ready=chars_ready,
                                                   allow_multi=(mode == 'linewise'))
            if _linewise_quality_ok(nl, info, len(ol)):
                out = dict(oc)
                out.update({
                    'ok': True, 'lines': nl, 'linewise_aligned': True, 'linewise_pending': False,
                    'linewise_info': info, 'linewise_ts': time.time(), 'align_note': note,
                    'manual_aligned': True, 'lyric_ver': LYRIC_CACHE_VER, 'key': key,
                    'time_ok': True,
                })
                try:
                    import smart_lyric as _sm_lw2
                    if _sm_lw2.is_live_like(item, str(out.get('match') or '')):
                        out['live_detected'] = True
                        out['live_reanchored'] = True
                except Exception:
                    pass
                out['cached'] = False
                out['took'] = round(time.time() - t0, 2)
                _job_set(key, name=name, stage='对轴完成', pct=100, done=True, error='')
                return _finalize_and_cache(key, out, dur)

        # 唢呐/器乐+人声采样特殊处理：有日语原曲 LRC（如标题【アイドル】或 Shazam 原曲）但全曲有效人声行太少时，
        # 用原曲日文 LRC 按音频能量包络整体平移对齐（不报错失败）。
        if (lang_req == 'ja' or _JA_KANA_RE.search(str(item.get('title') or '')) or len(asr_clean) < 4):
            ja_fb = _ja_lrc_flux_fallback(item, dur, q=q, asr_res=asr_res)
            if ja_fb:
                ja_fb.update({'lyric_ver': LYRIC_CACHE_VER, 'key': key, 'manual_aligned': True, 'cached': False})
                _job_set(key, name=name, stage='对轴完成', pct=100, done=True, error='')
                return _finalize_and_cache(key, ja_fb, dur)

        # 最后兜底：直接用本曲真实 ASR 原声识别行 + 时间戳
        if asr_res.get('ok') and len(asr_clean) >= 2:
            out = _asr_lyric_result(item, asr_res, lang_lbl=asr_eff_lang)
            out.update({'lyric_ver': LYRIC_CACHE_VER, 'key': key, 'manual_aligned': True, 'cached': False})
            _job_set(key, name=name, stage='对轴完成（使用本机识别歌词）', pct=100, done=True, error='')
            return _finalize_and_cache(key, out, dur)

        if cur and cur.get('lines'):
            cur = dict(cur)
            cur['align_note'] = cur.get('align_note') or '未完成自动对轴，保持当前时间轴'
            cur['cached'] = False
            # 现场/改编版未取得逐句人声重锚时不锁定为已校对，标记可疑以便上层重锚或用户固化
            try:
                import smart_lyric as _sm_lw3
                if _sm_lw3.is_live_like(item, str(cur.get('match') or '')) and not cur.get('live_reanchored'):
                    cur['live_detected'] = True
                    cur['live_reanchored'] = False
                    cur['timeline_suspect'] = True
                    cur['time_ok'] = False
                    cur['align_note'] = str(cur.get('align_note') or '') + '；现场/改编版未取得本曲逐句人声锚点，未套用原版时间轴'
            except Exception:
                pass
            _job_set(key, name=name, stage='保持原时间轴', pct=100, done=True, error='')
            return _finalize_and_cache(key, cur, dur, write=False)
        err = str((asr_res or {}).get('error') or '未找到可用歌词，也无法识别出人声时间轴')
        _job_set(key, name=name, stage='对轴失败', pct=100, done=True, error=err)
        return {'ok': False, 'key': key, 'error': err}
    except Exception as e:
        app.log('align_or_rebuild exception:', repr(e)[:150])
        _job_set(key, name=name, stage='对轴异常', pct=100, done=True, error=repr(e)[:120])
        return {'ok': False, 'key': key, 'error': '对轴异常：%s' % str(e)[:100]}


def _ja_lrc_flux_fallback(item, dur, q='', asr_res=None):
    """唢呐/纯器乐+人声采样时全曲 ASR 人声行太少：拿原曲日文 LRC 按包络/少量人声做整体平移，不报错。"""
    dur = _it_dur(item) or dur
    sid_hint = _read_songid_hint(item.get('key') or item.get('bvid') or '')
    qs = []
    if sid_hint:
        qs.append((str(sid_hint.get('title') or '') + ' ' + str(sid_hint.get('artist') or '')).strip())
    t = str(item.get('title') or '')
    m = re.findall(r'[\u3040-\u30ff\u4e00-\u9fff]{2,12}', t)
    for br in re.findall(r'[【\[（(「『]([^】\]）)」』]+)[】\]）)」』]', t):
        if _JA_KANA_RE.search(br):
            qs.append(br.strip())
    if sid_hint and sid_hint.get('title'):
        qs.append(str(sid_hint.get('title')))
    songs = []
    for s_q in qs[:3]:
        if not s_q:
            continue
        try:
            songs.extend(ne_search(s_q, limit=8, stype=1) or [])
        except Exception:
            pass
    best_ls = None
    best_key = None
    seen = set()
    for s in songs[:16]:
        sid = s.get('id')
        if not sid or sid in seen:
            continue
        seen.add(sid)
        try:
            ls = _clean_lrc_verbatim(parse_lrc(ne_lyric(sid)))
        except Exception:
            continue
        kst = _lrc_kana_stats(ls)
        if kst['kana_lines'] < 5:
            continue
        nm = str(s.get('name') or '')
        bonus = 0
        if sid_hint and sid_hint.get('title') and _norm(sid_hint.get('title')) == _norm(nm):
            bonus += 30
        for a in (s.get('artists') or []):
            if isinstance(a, dict) and sid_hint and sid_hint.get('artist') and _norm(a.get('name')) in _norm(sid_hint.get('artist')):
                bonus += 15
        rk = (bonus, kst['kana_lines'])
        if best_key is None or rk > best_key:
            best_key, best_ls, best_song = rk, ls, s
    if not best_ls:
        return None
    lines = best_ls
    delta = 0.0
    note = ''
    # 有少量 ASR 行时优先用文本投票偏移
    try:
        asr_ls = ((asr_res or {}).get('lines') or []) if asr_res else []
        if asr_ls and len(asr_ls) >= 2:
            d_vote, inl, _ = _text_vote_offset(lines, [(float(x[0]), str(x[1])) for x in asr_ls if len(x) >= 2])
            if d_vote is not None and inl >= 2:
                delta = d_vote
                note = '原曲日文 LRC 按识别到的少量人声锚点整体平移 %+0.1fs' % delta
    except Exception:
        pass
    if not note:
        try:
            pack = _audio_flux(item)
            if pack:
                s_best, b_sc, r_sc = _best_shift_stable(lines, pack, dur, span_max=45.0)
                delta = s_best
                note = '人声采样稀疏，已用原曲日文歌词按音频人声包络整体对轴 %+0.1fs' % delta
        except Exception:
            pass
    if not note:
        first_t = lines[0][0] if lines else 0.0
        delta = max(0.0, min(first_t, 2.0)) if first_t < 0 else -first_t + 12.0
        delta = 0.0 if first_t >= 0 else delta
        note = '人声采样稀疏，已直接套用原曲日文歌词（可手动微调对轴）'
    shifted = _build_shifted_lrc_lines(lines, delta, 1.0, dur)
    if len(shifted) < 4:
        shifted = _clean_shift_lines(lines, delta, dur)
        shifted = [[x[0], x[1]] for x in shifted]
    if len(shifted) < 3:
        return None
    return {
        'ok': True, 'source': 'netease', 'source_name': '网易云音乐',
        'match': str(best_song.get('name') or '') + (' - ' + ' / '.join(str(a.get('name')) for a in (best_song.get('artists') or []) if isinstance(a, dict) and a.get('name'))),
        'song_id': best_song.get('id'),
        'has_time': True, 'lines': shifted, 'time_ok': True,
        'linewise_aligned': True, 'linewise_pending': False,
        'ja_matched': True, 'lang_checked': True, 'lang_note': note, 'align_note': note,
        'auto_offset': round(delta, 2), 'vocal_sparse': True,
    }


def _finalize_and_cache(key, res, dur, write=True):
    res = dict(res)
    res.setdefault('lyric_ver', LYRIC_CACHE_VER)
    res['lyric_ver'] = LYRIC_CACHE_VER
    res['key'] = key
    if dur:
        res['duration'] = res.get('duration') or dur
    res.update(_lines_time_info(res, dur or _it_dur({'duration': res.get('duration')})))
    res = _ensure_phonetics_synced(res)
    _attach_cached_trans(key, res)
    if write and res.get('ok') and res.get('lines'):
        try:
            _write_cache(key, dict(res, cached=False))
        except Exception:
            pass
    return res


# ----------------------------------------------------------------------------
# 用户固化当前显示字幕（wave9-D）：唯一权威值，自动任务永不覆盖
# ----------------------------------------------------------------------------
def confirm_lyrics(key, lines, source='', match='', item=None, source_name='', client_ts=None, write=True):
    """把用户当前显示的字幕固化为唯一权威字幕：校验行 -> 标记 confirmed_by_user/manual_aligned ->
    清除 timeline_suspect/content_suspect 等可疑标记 -> 刷新 ts 原子写缓存 -> 写归档档案/索引。

    返回固化后的完整结果 dict；校验不通过返回 {'ok': False, 'error': ...}。
    """
    key = str(key or '').strip()
    if not key:
        return {'ok': False, 'error': '缺少 key'}
    clean = []
    for x in (lines or [])[:2000]:
        try:
            if isinstance(x, dict):
                tv = x.get('t') if x.get('t') is not None else x.get('time')
                t = float(tv)
                txt = str(x.get('text') if x.get('text') is not None else x.get('line') or '').strip()
            else:
                t = float(x[0])
                txt = str(x[1] or '').strip()
        except Exception:
            continue
        if not txt or t != t or t < 0 or t > 86400:
            continue
        clean.append([round(t, 2), txt[:500]])
    clean.sort(key=lambda r: r[0])
    out_lines = []
    for t, txt in clean:
        if out_lines and t <= out_lines[-1][0]:
            t = round(out_lines[-1][0] + 0.05, 2)
        if txt and (not out_lines or out_lines[-1][1] != txt or t - out_lines[-1][0] > 0.2):
            out_lines.append([t, txt])
    if len(out_lines) < 2:
        return {'ok': False, 'error': '当前没有可固化的有效字幕行（至少需要 2 行有效文本）'}
    it = item if isinstance(item, dict) else {}
    try:
        dur = float(it.get('page_duration') or it.get('duration') or 0) or _it_dur(it) or 0.0
    except Exception:
        dur = 0.0
    cur = _read_cache(key)
    cur = cur if isinstance(cur, dict) else {}
    # W15-A：固化前保存上一版缓存快照，支持一键撤销（防误点固化把错误时间轴锁死）
    _backup_p = _cache_path(key) + '.bak_before_confirm'
    try:
        if cur and not cur.get('confirmed_by_user') and os.path.isfile(_cache_path(key)):
            import shutil as _shutil_cf
            _shutil_cf.copy2(_cache_path(key), _backup_p)
    except Exception:
        pass
    src = str(source or cur.get('source') or 'manual').strip()[:60] or 'manual'
    match_s = str(match or cur.get('match') or it.get('title') or key).strip()[:200]
    now = time.time()
    res = dict(cur)
    res.update({
        'ok': True, 'key': key, 'source': src,
        'source_name': str(source_name or cur.get('source_name') or '用户固化字幕')[:80],
        'match': match_s, 'lines': out_lines, 'has_time': True, 'time_ok': True,
        'manual_aligned': True, 'confirmed_by_user': True, 'confirmed_ts': now,
        'smart_verified': True, 'verified': True, 'verified_audio': True,
        'linewise_aligned': True, 'linewise_pending': False, 'smart_pending': False,
        'timeline_suspect': False, 'content_suspect': False,
        'lyric_ver': LYRIC_CACHE_VER,
        'cached': False,
        'confirmed_source': {
            'source': src, 'match': match_s, 'lines_count': len(out_lines),
            'client_ts': client_ts, 'prev_ts': cur.get('ts'),
        },
    })
    for _dk in ('retime_unanchored', 'auto_align_unanchored', 'cache_health_note',
                'cache_guard_preserved', 'manual_preserved', 'degraded',
                'live_reanchor_blocked', 'coverage_guard_blocked', 'phonetics', 'phon_ver', 'trans'):
        res.pop(_dk, None)
    try:
        res = _finalize_and_cache(key, res, dur, write=False)
    except Exception:
        pass
    res['ok'] = True
    res['key'] = key
    res['source'] = src
    res['match'] = match_s
    res['lines'] = out_lines
    res['manual_aligned'] = True
    res['confirmed_by_user'] = True
    res['timeline_suspect'] = False
    res['content_suspect'] = False
    res['time_ok'] = True
    res['has_time'] = True
    res['cached'] = False
    res.pop('timeline_suspect', None)
    res.pop('content_suspect', None)
    res['ts'] = now
    try:
        _attach_phonetics(res)
    except Exception:
        pass
    if write:
        _write_cache(key, dict(res, cached=False, ts=now))
    try:
        import lyric_archive as _arc_cf
        _arc_cf.mark_confirmed(key, {'source': src, 'match': match_s, 'ts': now,
                                     'lines_count': len(out_lines)}, item=it or None,
                               lines_count=len(out_lines))
    except Exception:
        pass
    try:
        _ml_art('lyric', key, match_s or key, [_cache_path(key)], lines_count=len(out_lines),
                extra={'source': src, 'label': '用户固化字幕', 'confirmed_by_user': True, 'manual_aligned': True})
    except Exception:
        pass
    res['confirmed'] = True
    return res


def undo_confirm_lyrics(key, item=None):
    """撤销用户固化（W15-A）：恢复固化前缓存快照并清除档案固化标记，返回恢复后的缓存结果。"""
    key = str(key or '').strip()
    if not key:
        return {'ok': False, 'error': '缺少 key'}
    cp = _cache_path(key)
    bp = cp + '.bak_before_confirm'
    restored = False
    res = None
    try:
        if os.path.isfile(bp):
            import shutil as _shutil_uc
            _shutil_uc.copy2(bp, cp)
            try:
                _MEM.pop(cp, None)
            except Exception:
                pass
            res = _read_cache(key)
            try:
                os.remove(bp)
            except Exception:
                pass
            restored = True
    except Exception:
        restored = False
    if not isinstance(res, dict) or not res:
        cur = _read_cache(key) or {}
        res = dict(cur) if isinstance(cur, dict) else {}
        for _k in ('confirmed_by_user', 'confirmed_ts', 'confirmed_source', 'manual_aligned'):
            res.pop(_k, None)
        res['ok'] = True
        res['key'] = key
        res['cached'] = False
        if res.get('lines'):
            try:
                _write_cache(key, dict(res, cached=False))
            except Exception:
                pass
    else:
        res = dict(res)
        res.pop('confirmed_by_user', None)
        res.pop('confirmed_ts', None)
        res.pop('confirmed_source', None)
        res['ok'] = True
        res['key'] = key
        res['cached'] = False
    try:
        import lyric_archive as _arc_uc
        _arc_uc.unmark_confirmed(key, item=item if isinstance(item, dict) else None)
    except Exception:
        pass
    res['undone'] = True
    res['restored_from_backup'] = bool(restored)
    res['confirmed_by_user'] = False
    res['manual_aligned'] = bool(res.get('manual_aligned'))
    return res


# ----------------------------------------------------------------------------
# 中外对照译文：网易云 tlyric 优先，B站 AI 翻译轨兜底，严格按时间/文本一一对应不错位
# ----------------------------------------------------------------------------
def ne_lyric_tr(song_id):
    """获取网易云歌词翻译 tlyric.lyric 原文。"""
    ck = str(song_id)
    now = time.time()
    with _NE_TR_LOCK:
        hit = _NE_TR_CACHE.get(ck)
        if hit and now - hit[0] < 1800:
            return hit[1]
    url = 'https://music.163.com/api/song/lyric?id=%s&lv=1&kv=1&tv=-1' % song_id
    txt = ''
    try:
        j = _get_json(url)
        txt = (((j.get('tlyric') or {}).get('lyric')) or '')
    except Exception as e:
        app.log('ne lyric_tr failed:', repr(e)[:100])
        with _NE_TR_LOCK:
            hit = _NE_TR_CACHE.get(ck)
            if hit:
                return hit[1]
    if txt:
        with _NE_TR_LOCK:
            _NE_TR_CACHE[ck] = (now, txt)
            if len(_NE_TR_CACHE) > 400:
                for k, _ in sorted(_NE_TR_CACHE.items(), key=lambda kv: kv[1][0])[:60]:
                    _NE_TR_CACHE.pop(k, None)
    return txt


def _trans_cache_path(key):
    return os.path.join(LYRIC_DIR, _safe_key(key) + '.trans_v1.json')


def _lines_text_hash(lines):
    arr = [_line_text_of(x) for x in (lines or [])]
    return _hashlib.sha1(json.dumps(arr, ensure_ascii=False).encode('utf-8')).hexdigest()


def _attach_cached_trans(key, res):
    """若已有非空且与当前 lines 文本哈希匹配、格式版本为 v2 的译文缓存，附到 res['trans']。"""
    try:
        if not isinstance(res, dict) or not res.get('lines'):
            return
        cp = _trans_cache_path(key)
        if os.path.isfile(cp):
            with open(cp, 'r', encoding='utf-8') as f:
                d = json.load(f)
            tr = d.get('trans') or []
            if (d.get('ver') == 2 and d.get('lines_hash') == _lines_text_hash(res['lines'])
                    and len(tr) == len(res['lines']) and any(str(x or '').strip() for x in tr)):
                res['trans'] = tr
    except Exception:
        pass


def _clean_tr_lines(raw_lrc_text):
    ls = parse_lrc(raw_lrc_text)
    out = []
    for t, txt in ls:
        s = str(txt or '').strip()
        if not s or re.match(r'^(?:翻译|译者|歌词翻译|中文翻译|作词|作曲|编曲|制作人|歌词)\s*[:：]', s, re.I):
            continue
        if re.fullmatch(r'(?:\.{3,}|…+|\s*)', s):
            continue
        out.append([float(t), s])
    out.sort(key=lambda z: z[0])
    return out


def _map_tr_by_window(target_lines, tr_timed, start_offset=0, use_end=True):
    """严格单调一一映射，绝不错位串行：
    - 每行优先匹配「时间差最小且 <= 1.2s」的未消费译文（tlyric 与 lrc 时间戳一致时 dt=0，逐行精确对上）；
    - 同一行上时间几乎重合（<=0.05s）的多条译文合并到该行；
    - 1.2s 内没有译文时，仅在最近邻时间差 <=3.0s 且严格比相邻行更靠近本行时才填，并消费该译文指针；
    - 配不上给 ''，消费指针 used_up_to 只前进不后退，未匹配行不推进指针，绝不把下一行译文吞到上一行。
    """
    n = len(target_lines)
    trans = [''] * n
    used_up_to = int(start_offset) - 1
    m = len(tr_timed)
    if not m:
        return trans
    for i in range(n):
        try:
            l_t = float(target_lines[i][0])
        except Exception:
            continue
        prev_l = float(target_lines[i - 1][0]) if i > 0 else -1e9
        next_l = float(target_lines[i + 1][0]) if i + 1 < n else (l_t + 10.0)
        start_j = max(0, used_up_to + 1)

        # 1) 在剩余译文里找时间差最小的候选（只看前 8 个未消费项，O(1) 内完成）
        best_j, best_dt = -1, 999.0
        for j in range(start_j, min(m, start_j + 8)):
            tt = tr_timed[j][0]
            dt = abs(tt - l_t)
            if dt < best_dt:
                best_dt = dt
                best_j = j
        if best_j < 0:
            continue

        tt_best = tr_timed[best_j][0]
        dt_next = abs(tt_best - next_l) if i + 1 < n else 999.0
        dt_prev = abs(tt_best - prev_l) if i > 0 else 999.0
        # 属于本行：与上一行相比不串前（>= used 已由单调保证），且与下一行相比更接近本行（或 dt<=0.05 完全同戳）
        belongs_here = (dt_prev >= best_dt - 0.01) and (i + 1 >= n or best_dt <= dt_next + 0.01 or best_dt <= 0.05)
        if not belongs_here:
            continue

        if best_dt <= 1.2:
            txts = [str(tr_timed[best_j][1]).strip()]
            last_j = best_j
            # 同一时间戳附近的并列译文行（极少见）合并到同一行
            for j2 in range(best_j + 1, min(m, best_j + 4)):
                tt2 = tr_timed[j2][0]
                if abs(tt2 - tt_best) <= 0.05 and j2 > last_j:
                    txts.append(str(tr_timed[j2][1]).strip())
                    last_j = j2
            trans[i] = ' '.join([x for x in txts if x]).strip()
            used_up_to = last_j
        elif best_dt <= 3.0:
            # 最近邻 <=3.0s 才填：必须比下一行更近且落在 [l_t-1.5, l_t+max(4, next_t-l_t)] 内
            in_win = (l_t - 1.5) <= tt_best <= (l_t + max(4.0, next_l - l_t))
            if in_win and (i + 1 >= n or best_dt + 0.05 < dt_next):
                trans[i] = str(tr_timed[best_j][1]).strip()
                used_up_to = best_j
    return trans


def _map_tlyric_to_lines(cur_lines, lrc_lines, tr_lines, song_offset=0.0, song_scale=1.0):
    """把 tlyric 先与原 LRC 逐行配对，再映射到当前 lines（支持原文不变、仅时间轴被整体平移/逐句对齐的情况）。"""
    clean_lrc = _clean_lrc_verbatim(lrc_lines)
    if not clean_lrc or not tr_lines:
        return []
    norm_lrc_seq = [_ja_norm_txt(x[1]) for x in clean_lrc]
    n_cur = len(cur_lines)

    # 情形 A：当前 lines 就是这份原 LRC 平移时间得到的（行数一致且 >=90% 位置文本完全相同）→ 下标一一对应，重句也不会错
    if len(cur_lines) == len(clean_lrc):
        same_pos = sum(1 for i in range(n_cur) if _ja_norm_txt(cur_lines[i][1]) and _ja_norm_txt(cur_lines[i][1]) == norm_lrc_seq[i])
        if same_pos >= max(3, int(len(clean_lrc) * 0.9)):
            lrc_trans = _map_tr_by_window(clean_lrc, tr_lines)
            return list(lrc_trans)

    # 情形 B：单调文本匹配 current line -> clean_lrc 行号
    hit_cnt = 0
    ptr = 0
    line_to_lrc = []
    for x in cur_lines:
        nx = _ja_norm_txt(x[1])
        found = -1
        hi_j = min(len(clean_lrc), ptr + 30)
        for j in range(ptr, hi_j):
            if nx and nx == norm_lrc_seq[j]:
                found = j
                break
        if found < 0:
            for j in range(ptr, hi_j):
                if nx and _ja_sim(x[1], clean_lrc[j][1]) >= 0.86:
                    found = j
                    break
        line_to_lrc.append(found)
        if found >= 0:
            hit_cnt += 1
            ptr = found + 1

    if hit_cnt >= max(3, int(n_cur * 0.5)):
        lrc_trans = _map_tr_by_window(clean_lrc, tr_lines)
        trans = [''] * n_cur
        for i, li in enumerate(line_to_lrc):
            if 0 <= li < len(lrc_trans):
                trans[i] = lrc_trans[li]
        return trans

    # 情形 C：文本对不上（跨源 LRC），按偏移还原后做单调最近时间戳映射
    tr_adj = [[t * float(song_scale) + float(song_offset), tx] for t, tx in tr_lines]
    return _map_tr_by_window(cur_lines, tr_adj)

def _find_netease_song_id_for(item, res, key):
    """从当前缓存找 song_id：优先 res['song_id']，其次 match 标题搜 ne_search 并用 LRC 文本核验最匹配 id。"""
    sid = (res or {}).get('song_id')
    if sid:
        return sid
    if (res or {}).get('source') == 'netease' and (res or {}).get('candidate'):
        cand = str(res.get('candidate'))
        if cand.isdigit():
            return int(cand)
    m_txt = str((res or {}).get('match') or '')
    title_q = m_txt.split(' - ')[0].strip() if ' - ' in m_txt else ''
    qs = []
    if title_q and title_q.lower() not in ('asr', 'faster-whisper'):
        qs.append(title_q)
    for q in ((res or {}).get('queries') or [])[:2]:
        if q and q not in qs:
            qs.append(q)
    if not qs:
        qs = [x for x in _queries_for(item, '')[:2] if x]
    cur_lines = (res or {}).get('lines') or []
    best_sid, best_sc = None, 0.0
    for q in qs[:3]:
        try:
            songs = ne_search(q, limit=6, stype=1)
        except Exception:
            songs = []
        for rk, s in enumerate(songs or []):
            sid0 = s.get('id')
            if not sid0:
                continue
            sc = 10.0 - rk * 1.2 - abs(len(cur_lines) - 40) * 0.0
            try:
                cand_l = _clean_lrc_verbatim(parse_lrc(ne_lyric(sid0)))
            except Exception:
                cand_l = []
            if cand_l and cur_lines:
                r, avg, _ = _asr_match_info(cand_l, [(float(x[0]), str(x[1])) for x in cur_lines[:25]])
                sc += r * 60.0 + avg * 40.0
                if r < 0.15 and len(cur_lines) >= 5:
                    sc -= 40.0
            if sc > best_sc:
                best_sc, best_sid = sc, sid0
        if best_sid and best_sc >= 45.0:
            break
    return best_sid



import shutil as shutil
import glob as glob
# ----------------------------------------------------------------------------
# 外语原词为主（俄语/西里尔等）+ 沿用已验证中文时间轴 + 中文对照译文轨 + 罗马注音
# ----------------------------------------------------------------------------
_OTR_SCRIPTS = {
    'ru': re.compile(r'[\u0400-\u04ff]'),
    'ja': re.compile(r'[\u3040-\u30ff]'),
    'en': re.compile(r'[A-Za-z]'),
}


def _orig_tr_cjk_count(s):
    return len(re.findall(r'[\u4e00-\u9fff]', str(s or '')))


def _orig_tr_clean_cur(lines):
    out = []
    for i, l in enumerate(lines or []):
        if not isinstance(l, (list, tuple)) or len(l) < 2:
            continue
        t, txt = float(l[0]), str(l[1] or '').strip()
        if not txt:
            continue
        if i == 0 and t < 12 and ((':' in txt or '：' in txt) and len(txt) <= 24):
            continue
        if re.match(r'^(作词|作曲|编曲)\s*[:：]', txt):
            continue
        if re.match(r'^[（(]?(伴奏|间奏|纯音乐|音乐|前奏)', txt) or txt in ('♪', '（音乐）'):
            out.append({'t': t, 'cn': '', 'mark': '♪'})
            continue
        if _orig_tr_cjk_count(txt) < 2:
            continue
        out.append({'t': t, 'cn': txt, 'mark': ''})
    return out


def _orig_tr_pair_lrc(raw_lrc, raw_tr, parsed_lines=None):
    lrc = parsed_lines if parsed_lines is not None else (parse_lrc(raw_lrc or '') or [])
    clean = _clean_lrc_verbatim(lrc)
    clean_tr = _clean_tr_lines(raw_tr or '') if raw_tr else []
    m = []
    if clean_tr:
        try:
            m0 = _map_tr_by_window(clean, clean_tr)
            if isinstance(m0, list) and len(m0) == len(clean):
                m = [str(x or '').strip() for x in m0]
        except Exception:
            pass
    out = []
    for i, l in enumerate(clean):
        t = float(l[0]) if isinstance(l, (list, tuple)) else float(l.get('t') or 0)
        txt = str(l[1] if isinstance(l, (list, tuple)) else l.get('text') or '').strip()
        out.append((t, txt, m[i] if i < len(m) else ''))
    return out


def _orig_tr_sim_zh(a, b):
    a = re.sub(r'[\s\W_]+', '', str(a or ''))
    b = re.sub(r'[\s\W_]+', '', str(b or ''))
    if not a or not b:
        return 0.0
    sa = set(a[i:i+2] for i in range(max(1, len(a)-1))) if len(a) >= 2 else {a}
    sb = set(b[i:i+2] for i in range(max(1, len(b)-1))) if len(b) >= 2 else {b}
    inter = len(sa & sb)
    f1 = (2.0 * inter) / float(max(1, len(sa) + len(sb)))
    u = len(set(a) | set(b)) or 1
    jac = len(set(a) & set(b)) / float(u)
    return f1 * 0.75 + jac * 0.25


def _orig_tr_best_offset(orig_ts, cn_ts):
    hist = {}
    for t in cn_ts:
        for u in orig_ts:
            b = round((t - u) * 2) / 2.0
            if -180 <= b <= 180:
                hist[b] = hist.get(b, 0) + 1
    if not hist:
        return 0.0
    best_b = max(hist.items(), key=lambda kv: kv[1])[0]
    near = sorted([t - u for t in cn_ts for u in orig_ts if abs((t - u) - best_b) <= 1.5])
    return near[len(near)//2] if near else float(best_b)


def _orig_tr_align(cur_lines, orig_pairs, script_rx):
    cn = _orig_tr_clean_cur(cur_lines)
    sung = [x for x in cn if x['cn']]
    cn_ts = [x['t'] for x in sung]
    orig = []
    for p in orig_pairs:
        rt = str(p[1] or '').strip()
        if not script_rx.search(rt) or re.match(r'^(作词|作曲|编曲)', rt):
            continue
        if script_rx is _OTR_SCRIPTS.get('en') and _orig_tr_cjk_count(rt) >= 2:
            continue
        orig.append((float(p[0]), rt, str(p[2] or '').strip()))
    if len(orig) < 3 or not sung:
        return [], {'score': -1e9}
    off = _orig_tr_best_offset([p[0] for p in orig], cn_ts)
    orig_adj = sorted([(round(p[0] + off, 2), p[1], p[2]) for p in orig], key=lambda x: x[0])

    N, M = len(sung), len(orig_adj)
    INF = 1e12
    dp = [[INF] * (M + 1) for _ in range(N + 1)]
    bk = [[None] * (M + 1) for _ in range(N + 1)]
    dp[0][0] = 0.0
    for j in range(1, N + 1):
        tj = sung[j - 1]['t']
        next_tj = sung[j]['t'] if j < N else tj + 8.0
        for i1 in range(M + 1):
            if dp[j - 1][i1] < INF and dp[j - 1][i1] + 1.8 < dp[j][i1]:
                dp[j][i1] = dp[j - 1][i1] + 1.8
                bk[j][i1] = (i1, [])
        for i2 in range(0, M + 1):
            for k in (1, 2):
                i1 = i2 - k
                if i1 < 0 or dp[j - 1][i1] >= INF:
                    continue
                seg = orig_adj[i1:i2]
                dev = abs(seg[0][0] - tj)
                extra_pen = 0.0
                for gi in range(1, len(seg)):
                    ta = seg[gi][0]
                    if ta < tj + 0.4 or ta > next_tj + 2.0:
                        extra_pen += abs(ta - tj) * 0.3
                c = dp[j - 1][i1] + dev * 0.6 + extra_pen + (0.35 if k == 2 else 0.0)
                if c < dp[j][i2]:
                    dp[j][i2] = c
                    bk[j][i2] = (i1, seg)
    best_i, best_cost = 0, INF
    for i in range(M + 1):
        if dp[N][i] >= INF:
            continue
        v = dp[N][i] + 0.6 * (M - i)
        if v < best_cost:
            best_cost, best_i = v, i
    rows_by_slot = [[] for _ in range(N)]
    j, i = N, best_i
    while j > 0 and bk[j][i] is not None:
        i1, seg = bk[j][i]
        rows_by_slot[j - 1] = seg
        j, i = j - 1, i1

    sung_done = []
    out = []
    for idx, item in enumerate(sung):
        t = item['t']
        next_t = sung[idx + 1]['t'] if idx + 1 < len(sung) else t + 8.0
        seg = rows_by_slot[idx]
        blk = []
        if seg:
            n = len(seg)
            for gi, (ta, rt, zt) in enumerate(seg):
                tt = round(t, 2) if gi == 0 else round(
                    ta if (t + 0.5 <= ta <= next_t + 1.5) else (t + (next_t - t) * gi / float(n)), 2)
                blk.append([tt, rt, zt or item['cn']])
        else:
            best_s, best_pair = 0.42, None
            for pi in range(idx - 1, -1, -1):
                for span in (1, 2):
                    p0 = pi - span + 1
                    if p0 < 0:
                        continue
                    texts, zhs = [], []
                    ok2 = True
                    for pj in range(p0, pi + 1):
                        sb = sung_done[pj][2]
                        if not sb:
                            ok2 = False
                            break
                        for b in sb:
                            texts.append(b[1])
                            zhs.append(b[2])
                    if not ok2:
                        continue
                    s = _orig_tr_sim_zh(item['cn'], ''.join(zhs))
                    if s > best_s:
                        best_s, best_pair = s, (texts, zhs)
            if best_pair:
                texts, zhs = best_pair
                for gi, rtext in enumerate(texts):
                    tt = round(t, 2) if gi == 0 else round(t + (next_t - t) * gi / float(len(texts)), 2)
                    blk.append([tt, rtext, zhs[gi] or item['cn']])
        sung_done.append((idx, t, blk))
        out.extend(blk)
    for x in cn:
        if x['mark'] == '♪':
            mt = round(x['t'], 2)
            if all(abs(r[0] - mt) > 1.2 for r in out):
                out.append([mt, '♪', ''])
    out.sort(key=lambda r: r[0])
    for k in range(1, len(out)):
        if out[k][0] <= out[k - 1][0]:
            out[k][0] = round(out[k - 1][0] + 0.4, 2)
    direct_m = sum(1 for s in rows_by_slot if s)
    score = direct_m * 3.2 - best_cost * 0.35
    return out, {'off': round(off, 2), 'score': round(score, 2), 'direct_m': direct_m}


def _orig_tr_align_asr_anchors(cur_lines, orig_pairs, script_rx, asr_cyr_anchors):
    """无中文参照词时：用本地已识别出的真实原语 ASR 行时间点拟合全局偏移，铺原词+官方 tlyric，并补齐尾部重复副歌。"""
    orig = [(float(p[0]), str(p[1]).strip(), str(p[2] or '').strip()) for p in orig_pairs if script_rx.search(str(p[1] or ''))]
    if len(orig) < 4:
        return [], {'score': -1e9}
    anchor_ts = [t for t, _ in (asr_cyr_anchors or [])]
    ref_ts = anchor_ts if len(anchor_ts) >= 3 else [float(l[0]) for l in (cur_lines or []) if isinstance(l, (list, tuple))]
    orig_ts = [p[0] for p in orig]
    # 直方图找最优偏移（最大内点数，且优先只匹配单调一对一）
    hist = {}
    for tc in ref_ts:
        for tr in orig_ts:
            b = round((tc - tr) * 2) / 2.0
            if -180 <= b <= 180:
                hist[b] = hist.get(b, 0) + 1
    best_b = max(hist.items(), key=lambda kv: kv[1])[0] if hist else 0.0
    near = sorted([tc - tr for tc in ref_ts for tr in orig_ts if abs((tc - tr) - best_b) <= 2.0])
    off = near[len(near) // 2] if near else float(best_b)
    orig_adj = sorted([(round(p[0] + off, 2), p[1], p[2]) for p in orig], key=lambda x: x[0])

    # 统计与锚点拟合的吻合程度作为候选分
    matched_anchors = 0
    dev_sum = 0.0
    used_p = set()
    for ta in anchor_ts:
        best_j, best_d = -1, 3.0
        for j, (tt, _, _) in enumerate(orig_adj):
            if j in used_p:
                continue
            d = abs(tt - ta)
            if d < best_d:
                best_d, best_j = d, j
        if best_j >= 0:
            matched_anchors += 1
            dev_sum += best_d
            used_p.add(best_j)
    zh_n = sum(1 for r in orig_adj if r[2])

    fin = []
    # 主词：直接放置候选原词行（时间 t' = t + off，去重并严格递增）
    prev_t = -10.0
    for tt, rt, zt in orig_adj:
        if tt <= prev_t + 0.35:
            tt = round(prev_t + 0.4, 2)
        fin.append([tt, rt, zt])
        prev_t = tt

    # 尾部重复副歌补全：cur 中在最后一个已铺原词之后 >=8s 的段落（典型混音省略的第二遍副歌）
    tail_ref = [float(l[0]) for l in (cur_lines or []) if isinstance(l, (list, tuple)) and float(l[0]) > prev_t + 8.0]
    if tail_ref and len(orig) >= 6:
        t_start = min(tail_ref) - 0.4
        # 若尾部 ASR 结尾还有 'Thank you' 等致谢短尾，限制复用跨度不超过合理副歌长度（22~30s）
        t_end = max(tail_ref) + 2.5
        if t_end - t_start > 32:
            t_end = t_start + 26.0
        # 取前段已铺原词中的副歌核心组（用与后半重复率最高的连续 5 句唱词片段；无重复则取中后段 5 句）
        sung_fin = [r for r in fin if r[1] != '♪']
        block_n = 5 if len(sung_fin) >= 6 else max(3, len(sung_fin) // 2)
        # 从后半找最常重复出现的连续 5 句块（副歌特征）：简单取末尾 5 句中的连续唱词段
        chorus = sung_fin[-block_n:]
        # 修正 chorus 首行尽量是主题句（如 Группа крови 出现频次最高的行）
        c0 = chorus[0][0]
        rel = [r[0] - c0 for r in chorus]
        span_orig = max(4.0, rel[-1])
        span_target = max(14.0, min(27.0, t_end - t_start - 2.0))
        scale = span_target / span_orig if span_orig > 0 else 1.0
        for gi, r in enumerate(chorus):
            tt = round(t_start + rel[gi] * scale, 2)
            fin.append([tt, r[1], r[2]])
    # 间奏 ♪ 提示：主词大空档（>25s）中点加一行 ♪ 帮助用户知道正在间奏
    sung_only = [r for r in fin if r[1] != '♪']
    gaps_marks = []
    for k in range(1, len(sung_only)):
        a, b = sung_only[k - 1][0], sung_only[k][0]
        if b - a >= 26.0:
            mid = round((a + b) / 2.0, 2)
            if all(abs(r[0] - mid) > 2.0 for r in fin):
                gaps_marks.append([mid, '♪', ''])
    fin.extend(gaps_marks)
    fin.sort(key=lambda r: r[0])
    for k in range(1, len(fin)):
        if fin[k][0] <= fin[k - 1][0]:
            fin[k][0] = round(fin[k - 1][0] + 0.4, 2)
    # 供统一写缓存结构兼容：[t, text, zh]
    score = matched_anchors * 4.0 - dev_sum * 1.2 + min(zh_n, 20) * 0.15
    return fin, {'off': round(off, 2), 'score': round(score, 2), 'direct_m': matched_anchors}


def _orig_tr_has_cyr_asr_cache(safe_key):
    for _suf in ('.linewise_asr.json', '.local_asr.json'):
        _p = os.path.join(LYRIC_DIR, str(safe_key) + _suf)
        try:
            if os.path.isfile(_p):
                with open(_p, 'r', encoding='utf-8') as _f:
                    _d = json.load(_f)
                _n = sum(1 for _l in (_d.get('lines') or []) if isinstance(_l, (list, tuple)) and len(_l) > 1 and re.search(r'[\u0400-\u04ff]', str(_l[1] or '')))
                if _n >= 3:
                    return True
        except Exception:
            pass
    return False


def _orig_tr_backup_path(key, suffix=''):
    return os.path.join(LYRIC_DIR, _safe_key(key) + '.pre_orig_tr' + suffix + '.json')


def build_orig_translation_lyrics(item, script=None, undo=False, cur_res=None, auto=False):
    """把「翻译词当主词」重建为「外文原词为主 + 罗马注音 + 中文对照」。
    - 时间轴沿用当前已验证准确的中文时间轴骨架；
    - 官方 tlyric 或当前中文翻译放入原生对照轨（.trans_v1.json + res['trans']），行数与主词严格一致；
    - phonetics 由项目 phonetics.py 生成对应语言罗马注音；
    - manual_aligned=True 防止 smart_lyric 后台自动纠错覆盖；undo=True 一键恢复备份。
    全程纯网络 LRC HTTP 请求（低速逐个拉取避免限流），不下载音频、不跑 GPU/云 ASR。
    """
    item = dict(item or {})
    key = str(item.get('key') or item.get('bvid') or '')
    if not key:
        return {'ok': False, 'error': '缺少曲目 key'}
    t0 = time.time()
    tr_path = _trans_cache_path(key)
    bak_lyr = _orig_tr_backup_path(key)
    bak_tr = _orig_tr_backup_path(key, '.trans_v1')

    if undo:
        if not os.path.isfile(bak_lyr):
            return {'ok': False, 'error': '没有找到可恢复的备份歌词'}
        try:
            with open(bak_lyr, 'r', encoding='utf-8') as f:
                old = json.load(f)
            _write_cache(key, old)
            try:
                if os.path.isfile(bak_tr):
                    shutil.copyfile(bak_tr, tr_path)
                elif os.path.isfile(tr_path):
                    os.remove(tr_path)
            except Exception:
                pass
            old.pop('orig_tr_pair', None)
            old = dict(old, ok=True, key=key, cached=True)
            return {'ok': True, 'undone': True, 'res': old, 'count': len(old.get('lines') or [])}
        except Exception as e:
            return {'ok': False, 'error': '恢复失败：' + str(e)[:80]}

    cur = cur_res if isinstance(cur_res, dict) and cur_res.get('lines') else _read_cache(key)
    if cur and cur.get('orig_tr_pair') and os.path.isfile(bak_lyr):
        try:
            with open(bak_lyr, 'r', encoding='utf-8') as f:
                _b0 = json.load(f)
            if _b0 and _b0.get('lines'):
                cur = _b0
        except Exception:
            pass
    if not cur or not cur.get('lines'):
        return {'ok': False, 'error': '当前没有可参照时间轴的歌词'}

    title = str(item.get('search_title') or item.get('title') or cur.get('title') or '')
    if not script:
        if re.search(r'[\u0400-\u04ff]{2,}', title):
            script = 'ru'
        elif re.search(r'[\u3040-\u30ff]{2,}', title):
            script = 'ja'
        else:
            script = 'en'
    if script not in _OTR_SCRIPTS:
        script = 'ru'
    script_rx = _OTR_SCRIPTS[script]

    cn_items = _orig_tr_clean_cur(cur['lines'])
    sung = [x for x in cn_items if x['cn']]
    asr_ref_mode = (len(sung) < 3)
    asr_cyr_anchors = []
    if asr_ref_mode and script == 'ru':
        # ASR 把俄语听成英文假词时：读取本地 linewise/local ASR 中识别对了的真实俄语行作为发音时间锚点
        for _suf in ('.linewise_asr.json', '.local_asr.json'):
            _ap = os.path.join(LYRIC_DIR, _safe_key(key) + _suf)
            try:
                if os.path.isfile(_ap):
                    with open(_ap, 'r', encoding='utf-8') as _af:
                        _ad = json.load(_af)
                    for _l in (_ad.get('lines') or []):
                        if isinstance(_l, (list, tuple)) and len(_l) > 1 and script_rx.search(str(_l[1] or '')):
                            _tt = float(_l[0])
                            _tx = str(_l[1]).strip()
                            if not re.search(r'МУЗЫКА|ДИНАМИЧ', _tx, re.I) and _tt < 115:
                                asr_cyr_anchors.append((_tt, _tx))
            except Exception:
                pass
        # 按时间排序去重
        asr_cyr_anchors = sorted(asr_cyr_anchors, key=lambda x: x[0])

    # 构造搜索查询：完整标题 + 分P标题里的外文原词短语 + 当前已匹配 query
    raw_titles = [str(item.get('title') or ''), str(item.get('part') or ''), str(cur.get('query') or '')]
    queries = []
    _cq = re.sub(r'\s+', ' ', str(cur.get('query') or '')).strip()
    if 3 <= len(_cq) <= 55:
        queries.append(_cq)
    for _qsp in list(queries[:1]):
        _q2 = re.sub(r'(?<=[\u4e00-\u9fff])(?=[A-Za-z\u0400-\u04ff])|(?<=[A-Za-z\u0400-\u04ff])(?=[\u4e00-\u9fff])', ' ', _qsp)
        if _q2 != _qsp and _q2 not in queries:
            queries.insert(1, _q2)
    if script == 'ru':
        for tx in raw_titles:
            for m in re.findall(r'[А-Яа-яЁё][А-Яа-яЁё\s\-]{1,45}', tx):
                m = re.sub(r'\s+', ' ', m).strip(' -')
                if len(m) >= 3 and m not in queries:
                    queries.append(m)
    for q0 in raw_titles:
        q0 = re.sub(r'[【\[].*?[】\]]', ' ', q0)
        # W18-L：通用规则——去掉「游戏/栏目名｜《歌名》」这类前置标签（后接《或外文原文时），不再特判某个游戏名
        q0 = re.sub(r'^[^《【\[]{1,12}?[｜|:：]\s*(?=[《【\[A-Za-z\u0400-\u04ff])', '', q0).strip()
        q0 = re.sub(r'\s+', ' ', q0)
        if 2 <= len(q0) <= 50 and q0 not in queries:
            queries.append(q0)
    queries = queries[:5]

    pool = {}
    for q in queries:
        try:
            for s in ne_search(q, limit=10) or []:
                sid = s.get('id')
                if sid and sid not in pool:
                    pool[sid] = s
        except Exception:
            pass
    # 歌名亲和过滤：若过滤后候选>=3 则优先只看歌名含外文字母/原曲词根的候选
    # W18-L：通用化——通用查询噪声词表 + 从标题/查询中动态提取的版本关键词（remix/live/acoustic 等），
    # 不再对具体作品名/具体版本名（如某个 Remix 名）写特判与权重。
    _GEN_QUERY_NOISE = {'remix', 'mix', 'cover', 'version', 'ver', 'karaoke', 'official', 'music',
                        'video', 'bilibili', 'live', 'acoustic', 'instrumental', 'edit', 'remaster',
                        'mv', 'pv', 'slowed', 'sped', 'nightcore'}
    key_tokens = set()
    for w in re.findall(r'[\u0400-\u04ffA-Za-z]{4,}', ' '.join([title, str(cur.get('query') or '')])):
        wl = w.lower()
        if wl not in _GEN_QUERY_NOISE:
            key_tokens.add(wl)
    def _name_aff(nm):
        nl = str(nm or '').lower()
        hit = sum(1 for w in key_tokens if w in nl)
        has_orig_script = bool(script_rx.search(str(nm or '')))
        return hit + (1 if has_orig_script else 0)
    _VER_VOCAB = ('remix', 'mix', 'live', 'acoustic', 'instrumental', 'cover', 'dj', 'version', 'ver',
                  'slowed', 'sped', 'nightcore', '8d')
    _ver_tags = [v for v in _VER_VOCAB if re.search(r'(?<![A-Za-z])' + re.escape(v) + r'(?![A-Za-z])', (title + ' ' + _cq).lower())]
    def _pool_rank(sid):
        nm = str(use_pool[sid].get('name') or '').lower()
        bonus = sum(3 if v in ('remix', 'mix', 'live') else 2 for v in _ver_tags if v in nm)
        return bonus + _name_aff(nm)
    aff_pool = {sid: s for sid, s in pool.items() if _name_aff(s.get('name')) >= 1}
    use_pool = aff_pool if len(aff_pool) >= 3 else pool
    # 先把含版本关键词的候选置顶，保证同版本原词参与评估
    ordered_sids = sorted(use_pool.keys(), key=lambda sid: (-_pool_rank(sid), list(use_pool.keys()).index(sid)))
    for sid, s in pool.items():
        if sid not in ordered_sids and any(v in str(s.get('name') or '').lower() for v in _ver_tags):
            ordered_sids.append(sid)
    cand_list = [{'sid': sid, 'name': str(use_pool[sid].get('name') or ''), 'local_lines': None, 'local_tr_sid': sid}
                 for sid in ordered_sids[:18]]

    # 本地歌词缓存目录中已有的同语种原词 LRC 也作为候选（不重拉 lrc，直接复用本地行并用 song_id 取 tlyric）
    try:
        _all_kw = (title + ' ' + str(cur.get('match') or '') + ' ' + _cq).lower()
        for _fp in sorted(glob.glob(os.path.join(LYRIC_DIR, '*.json')), key=lambda f: -os.path.getmtime(f)):
            if _fp.endswith('.trans_v1.json') or _fp in (bak_lyr, bak_tr):
                continue
            _bn = os.path.basename(_fp)[:-5]
            if '.' in _bn or _bn.startswith(_safe_key(key)):
                continue   # 排除本曲自身缓存与所有带副后缀的文件
            if len([c for c in cand_list if c.get('local_lines')]) >= 8:
                break
            try:
                with open(_fp, 'r', encoding='utf-8') as _lf:
                    _ld = json.load(_lf)
                if not isinstance(_ld, dict) or not _ld.get('lines') or _ld.get('orig_tr_pair'):
                    continue
                _ll = _ld['lines']
                _nl = sum(1 for _x in _ll if isinstance(_x, (list, tuple)) and len(_x) > 1 and script_rx.search(str(_x[1] or '')))
                if _nl < 4:
                    continue
                _mtext = str(_ld.get('match') or '') + ' ' + str(_ld.get('query') or '')
                _mlow = _mtext.lower()
                # 需与当前曲目共享至少一个 >=4 字符的西里尔/拉丁词或 >=2 字中文词
                _kw_shared = False
                for _w in re.findall(r'[\u0400-\u04ffA-Za-z]{4,}|[\u4e00-\u9fff]{2,5}', _all_kw):
                    if len(_w) >= 2 and _w in _mlow and _w.lower() not in _GEN_QUERY_NOISE:
                        _kw_shared = True; break
                if not _kw_shared:
                    continue
                _lsid = _ld.get('song_id') or None
                _lkey = _lsid if _lsid else ('local:' + _bn)
                if any(str(c['sid']) == str(_lkey) for c in cand_list):
                    continue
                cand_list.insert(0, {'sid': _lkey, 'name': str(_ld.get('match') or _bn), 'local_lines': _ll, 'local_tr_sid': _lsid})
            except Exception:
                continue
    except Exception:
        pass

    best = None
    for cinfo in cand_list[:26]:
        sid = cinfo['sid']
        try:
            raw_lrc = None
            if cinfo.get('local_lines') is None:
                raw_lrc = ne_lyric(sid)
                if not raw_lrc:
                    time.sleep(0.8)
                    raw_lrc = ne_lyric(sid)
                if not raw_lrc:
                    continue
            raw_tr = None
            _tr_id = cinfo.get('local_tr_sid') or (sid if not str(sid).startswith('local:') else None)
            if _tr_id:
                try:
                    raw_tr = ne_lyric_tr(_tr_id)
                except Exception:
                    raw_tr = None
            pairs_all = _orig_tr_pair_lrc(raw_lrc, raw_tr, parsed_lines=cinfo.get('local_lines'))
            orig_only = [p for p in pairs_all if script_rx.search(p[1]) and not re.match(r'^(作词|作曲|编曲)', p[1])]
            if asr_ref_mode:
                fin, info = _orig_tr_align_asr_anchors(cur['lines'], orig_only, script_rx, asr_cyr_anchors)
            else:
                fin, info = _orig_tr_align(cur['lines'], orig_only, script_rx)
            if len(fin) < 4:
                continue
            sc = float(info.get('score') or -999)
            # 版本关键词一致时加分（任何 Remix/Live/Acoustic 等通用版本词，不针对具体版本名）
            nm_l = str(cinfo.get('name') or '').lower()
            ver_bonus = sum(3.0 if v in ('remix', 'mix', 'live', 'acoustic') else 1.5 for v in _ver_tags if v in nm_l)
            sc += ver_bonus + 0.5 * min(3, _name_aff(nm_l))
            if best is None or sc > best['score']:
                best = {'sid': sid, 'name': str(cinfo.get('name') or ''), 'score': sc, 'fin': fin, 'info': info}
        except Exception:
            continue
        time.sleep(0.1)

    if not best:
        return {'ok': False, 'error': '暂未找到可匹配时间轴的外文原词 LRC，已保留当前歌词'}
    fin = best['fin']
    n_ru_lines = sum(1 for _, m, _ in fin if script_rx.search(m))
    # 安全阈值：原词行太少（如全是 ♪）不覆盖
    if n_ru_lines < max(3, int(len(sung) * 0.35)):
        return {'ok': False, 'error': '找到的原词覆盖不足，已保留当前歌词'}
    if auto and float(best['score']) < 6.0:
        return {'ok': False, 'error': '原词时间轴匹配置信度偏低，保留当前歌词'}

    # 写前备份原中文歌词与译文（仅首次转换时备份，重复转换不覆盖最初备份）
    if not cur.get('orig_tr_pair'):
        try:
            if not os.path.isfile(bak_lyr):
                tmp_b = bak_lyr + '.tmp.%d' % os.getpid()
                with open(tmp_b, 'w', encoding='utf-8') as f:
                    json.dump(cur, f, ensure_ascii=False)
                os.replace(tmp_b, bak_lyr)
        except Exception:
            pass
        try:
            if os.path.isfile(tr_path) and not os.path.isfile(bak_tr):
                shutil.copyfile(tr_path, bak_tr)
        except Exception:
            pass

    lang_lbl = {'ru': '俄语', 'ja': '日语', 'en': '外语'}.get(script, '外语')
    new_lines = [[float(t), str(txt)] for (t, txt, _) in fin]
    trans_list = [str(z or '').strip() for (_, _, z) in fin]
    base_match = str(cur.get('match') or '').strip()
    if '｜' in base_match and base_match.endswith('原词+中译'):
        base_match = base_match.split('｜')[0]
    out = dict(cur)
    out.update({
        'ok': True, 'key': key, 'lines': new_lines,
        'source': cur.get('source') or 'netease',
        'source_name': lang_lbl + '原词+中文对照（时间轴沿用原翻译）',
        'match': (base_match or best['name'] or key) + '｜' + lang_lbl + '原词+中译',
        'orig_tr_pair': True, 'orig_tr_script': script, 'orig_tr_sid': best['sid'],
        'manual_aligned': True, 'smart_verified': True,   # 保护不被后台自动核验覆盖（smart_lyric 直接秒回）
        'linewise_aligned': True, 'time_ok': True, 'has_time': True,
        'trans': trans_list, 'phon_ver': 0,
        'lyric_ver': LYRIC_CACHE_VER, 'duration': cur.get('duration') or item.get('duration') or 0,
        'took': round(time.time() - t0, 2), 'cached': False,
    })
    out.pop('timeline_suspect', None)
    out.pop('match_note', None)
    _ensure_phonetics_synced(out)
    _write_cache(key, out)
    try:
        tmp_t = tr_path + '.tmp.%d' % os.getpid()
        with open(tmp_t, 'w', encoding='utf-8') as wf:
            json.dump({
                'ver': 2, 'lines_hash': _lines_text_hash(out['lines']),
                'trans': trans_list, 'src': lang_lbl + '原曲中译对照（沿用原时间轴）',
                'ts': time.time(),
            }, wf, ensure_ascii=False)
        os.replace(tmp_t, tr_path)
    except Exception:
        pass
    try:
        _ml_log('lyric', '原词+中译重建', detail='key=%s；将中文翻译主词换为%s原词并沿用原中文时间轴；行数=%d' % (key, lang_lbl, len(out['lines'])))
    except Exception:
        pass
    return {'ok': True, 'key': key, 'res': out, 'count': len(out['lines']),
            'match': out['match'], 'off': best['info'].get('off'), 'script': script}


def _retime_clean_lrc_lines(raw_lines, dur=0.0):
    out = []
    for l in raw_lines or []:
        try:
            if isinstance(l, dict):
                t, txt = float(l.get('t') or l.get('time') or 0), str(l.get('text') or '').strip()
            else:
                t, txt = float(l[0]), str(l[1] or '').strip()
        except Exception:
            continue
        txt = re.sub(r'[\ufeff\u200b]', '', txt).strip()
        txt = re.sub(r'^\[\d+:\d+(?:\.\d+)?\]\s*', '', txt)
        if not txt:
            continue
        if re.match(r'^(作词|作曲|编曲|制作|混音|和声编写|录音|后期|OP|SP|词|曲|词曲)\s*[:：]', txt, re.I):
            continue
        try:
            import phonetics as _pf
            if _pf.is_credit_line(txt):
                continue
        except Exception:
            pass
        # 制作名单含歌手的多角色署名行（如「编曲：xxx」已滤，过滤「xxx/xxx-歌名」标题署名头）
        if t < 30 and len(txt) < 36 and re.search(r'[:：]| - ', txt) and len(re.findall(r'[\u4e00-\u9fff]', txt)) < 8:
            continue
        if dur and dur > 30 and t > dur * 1.3:
            continue
        if len(re.findall(r'[\u4e00-\u9fffA-Za-z0-9]', txt)) < 2 and txt not in ('♪',):
            continue
        out.append([round(max(0.0, t), 2), txt])
    out.sort(key=lambda z: z[0])
    # 去掉相邻完全重复的时间戳保护
    clean = []
    for r in out:
        if clean and r[0] <= clean[-1][0]:
            r = [round(clean[-1][0] + 0.4, 2), r[1]]
        clean.append(r)
    return clean


def retime_lrc_lines_to_text(raw_lrc_lines, dur=0.0):
    clean = _retime_clean_lrc_lines(raw_lrc_lines, dur)
    return '\n'.join(txt for (_, txt) in clean), clean


def _orig_lrc_name_score(nm, clean, q, dur=0.0, sdt=0.0, prefer_live=None, asr_span=None):
    """原词 LRC 候选打分（纯函数，可离线测试）：歌名相关 + 版本匹配（现场/录音室/时长/首行延迟）
    + W21-L 本曲人声跨度一致性（asr_span=(first,last) 时，优先时间跨度覆盖整段真实人声的完整版本，
    降权只覆盖到一半/缺开头或结尾的短版/异版候选）。"""
    nm = str(nm or '')
    q = str(q or '')
    sc = 0.0
    nm_clean = re.sub(r'[（(【\[].*?[）)】\]]', '', nm).strip()
    if q in nm or q in nm_clean:
        sc += 20.0
    if q == nm_clean or q == nm:
        sc += 10.0
    try:
        n_lines = len(clean or [])
    except Exception:
        n_lines = 0
    sc += min(15.0, n_lines * 0.2)
    if '串烧' in nm or '合集' in nm:
        sc -= 8.0
    if re.search(r'(?i)(\bMiX\b|铃声|ringtone|片段|short|cut)', nm) and not re.search(r'(?i)(\bMiX\b|铃声|ringtone)', q):
        sc -= 16.0
    live_q = bool(re.search(r'(?i)(?<![A-Za-z])live(?![A-Za-z])|现场|演唱会|巡演|unplugged|不插电', q))
    live_nm = bool(re.search(r'(?i)(?<![A-Za-z])live(?![A-Za-z])|现场|演唱会|巡演|unplugged|不插电', nm))
    want_live = live_q or (bool(prefer_live) if prefer_live is not None else False)
    if want_live:
        # 现场视频优先选现场版 LRC；现场版首行通常有较长前奏/串场，不应因首行晚而被误罚
        if live_nm:
            sc += 12.0
        else:
            sc -= 6.0
    elif live_nm:
        # 非现场视频不要优先套用现场版时间轴（现场版前奏/串场/间奏与录音室差异大）
        sc -= 10.0
    try:
        first_t = float((clean or [[0.0]])[0][0])
        last_t = float((clean or [[0.0]])[-1][0])
    except Exception:
        first_t, last_t = 0.0, 0.0
    try:
        d = float(dur or 0)
    except Exception:
        d = 0.0
    if d > 30:
        # 首行过晚（>35% 曲长且 >45s）多为另一现场版本的长前奏，降权
        if first_t > max(45.0, d * 0.35):
            sc -= 12.0
        # 末行覆盖比例不合理降权
        if last_t > d * 1.2:
            sc -= 8.0
        elif last_t < d * 0.45:
            sc -= 8.0
    # W21-L：用本曲真实人声跨度校正版本选择（短版/删段版即使歌名更匹配也不该盖过覆盖整段人声的完整版）
    try:
        if asr_span and len(asr_span) >= 2:
            a0, a1 = float(asr_span[0]), float(asr_span[1])
            if a1 - a0 >= 20.0:
                ov = max(0.0, min(last_t, a1) - max(first_t, a0)) / (a1 - a0)
                if ov >= 0.85:
                    sc += 10.0
                elif ov >= 0.68:
                    sc += 3.0
                else:
                    sc -= 12.0
                if last_t < a1 - 12.0:
                    sc -= 8.0
                if first_t > a0 + 15.0:
                    sc -= 6.0
                if last_t > a1 + 18.0:
                    sc -= 4.0
    except Exception:
        pass
    try:
        sdt_f = float(sdt or 0)
    except Exception:
        sdt_f = 0.0
    if d > 30 and sdt_f > 30:
        diff = abs(sdt_f - d)
        if diff <= max(6.0, d * 0.08):
            sc += 8.0
        else:
            sc -= min(15.0, diff / max(1.0, d) * 20.0)
    return round(sc, 3)


def search_orig_lrc_preview(song_query, dur=0.0, prefer_live=None, key='', asr_span=None):
    """按歌名搜索干净的原版 LRC（纯网络检索，不跑识曲、不跑 GPU）。返回 {ok, lines, lrc_text, match, query}。

    prefer_live: 现场/改编版视频传 True 时优先现场版 LRC、并优先带 Live/现场 的查询词。
    key/asr_span: W21-L，提供本曲 key 或已有 ASR 缓存时按本曲真实人声跨度优先选覆盖完整的版本。
    """
    q = str(song_query or '').strip()
    if len(q) < 1:
        return {'ok': False, 'error': '请输入歌名关键词'}
    if not asr_span and key:
        try:
            asr_span = _cached_asr_span_loose(key, dur)
        except Exception:
            asr_span = None
    pool = {}
    q_tries = [q, q + ' 原唱']
    if prefer_live:
        q_tries = [q + ' Live', q + ' 现场', q, q + ' 原唱']
    for q_try in q_tries:
        try:
            for s0 in ne_search(q_try, limit=8) or []:
                sid = s0.get('id')
                if sid and sid not in pool:
                    pool[sid] = s0
        except Exception:
            pass
        time.sleep(0.08)
    best = None
    want_no_inst = ('伴奏' not in q and '纯音乐' not in q)
    for sid, s0 in list(pool.items())[:16]:
        nm = str(s0.get('name') or '')
        if want_no_inst and ('伴奏' in nm or 'instrumental' in nm.lower()):
            continue
        try:
            raw = ne_lyric(sid)
            if not raw:
                continue
            parsed = parse_lrc(raw) or []
            clean = _retime_clean_lrc_lines(parsed, dur)
            if len(clean) < 6:
                continue
            sdt = s0.get('dt') or s0.get('duration') or 0
            if not sdt:
                try:
                    sdt = (s0.get('album') or {}).get('dt') or 0
                except Exception:
                    sdt = 0
            sc = _orig_lrc_name_score(nm, clean, q, dur=dur, sdt=sdt, prefer_live=prefer_live, asr_span=asr_span)
            if best is None or sc > best['sc']:
                artist = ''
                ar = s0.get('ar') or s0.get('artists') or []
                if isinstance(ar, list) and ar:
                    artist = ' / '.join(str(a.get('name') or '') for a in ar[:2] if isinstance(a, dict))
                label = (artist + ' - ' if artist else '') + nm
                best = {'sid': sid, 'name': nm, 'sc': sc, 'clean': clean, 'label': label}
        except Exception:
            continue
        time.sleep(0.08)
    if not best:
        return {'ok': False, 'error': '曲库里未找到《%s》的可用原词 LRC，可在下方手动粘贴歌词文字' % q}
    txt = '\n'.join(x[1] for x in best['clean'])
    return {'ok': True, 'query': q, 'match': best['label'], 'sid': best['sid'],
            'lines': best['clean'], 'lrc_text': txt, 'count': len(best['clean']),
            'asr_span': list(asr_span) if asr_span else None}


def retime_song_by_name(item, song_query='', lrc_text=None, lines=None):
    """不依赖听歌识曲：用指定歌名原词（或用户给定歌词文字）+ 本曲中文人声锚点重新打时间轴。

    复用本地已缓存的 zh 识别锚点；没有或旧缓存是错误英文语种时，仅做一次强制 lang='zh' 的中文转写
    （manual=True 用户主动点击触发，全局 GPU 槽位串行保护，完成后落缓存后续重打轴零 GPU）。
    """
    t0 = time.time()
    item = dict(item or {})
    key = str(item.get('key') or item.get('bvid') or '')
    if not key:
        return {'ok': False, 'error': '缺少曲目 key'}
    dur = float(item.get('page_duration') or item.get('duration') or 0) or _it_dur(item) or 180.0

    _prefer_live = False
    try:
        import smart_lyric as _sm_rs
        _prefer_live = bool(_sm_rs.is_live_like(item))
    except Exception:
        _prefer_live = bool(re.search(r'(?i)(?<![A-Za-z])live(?![A-Za-z])|现场|演唱会|巡演|unplugged|不插电', str(item.get('title') or '')))

    lrc_lines = None
    match_label = ''
    if lines and isinstance(lines, list):
        lrc_lines = _retime_clean_lrc_lines(lines, dur)
        match_label = str(song_query or item.get('title') or '') + '（自定义文本）'
    elif lrc_text and str(lrc_text).strip():
        parsed_l = []
        for ln in str(lrc_text).splitlines():
            ln = ln.strip()
            if ln:
                parsed_l.append((0.0, ln))
        lrc_lines = _retime_clean_lrc_lines(parsed_l, dur)
        # 用户粘贴/编辑后的纯文本行：借原候选 LRC 的自然时间间隔作初值（供逐句对轴参考节奏）
        _guess_ts = None
        if song_query:
            try:
                _pv0 = search_orig_lrc_preview(song_query, dur=dur, prefer_live=_prefer_live, key=key)
                if _pv0.get('ok') and _pv0.get('lines'):
                    _guess_ts = [r[0] for r in _pv0['lines']]
            except Exception:
                pass
        _n_g = max(1, len(lrc_lines) - 1)
        for idx0, r in enumerate(lrc_lines):
            if _guess_ts and abs(len(_guess_ts) - len(lrc_lines)) <= 8:
                gi = min(len(_guess_ts) - 1, int(round(idx0 * (len(_guess_ts) - 1) / float(_n_g))))
                r[0] = round(float(_guess_ts[gi]), 2)
            else:
                r[0] = round(8.0 + idx0 * (dur * 0.78) / float(_n_g), 2)
        match_label = str(song_query or item.get('title') or '') + '（自定义文本）'
    else:
        q = str(song_query or '').strip()
        if not q:
            # 优先采用 Shazam 识曲已识别出的真实歌名（自制OP/二创标题与原曲无关时最有用）
            _sid_q = ''
            try:
                _sp0 = os.path.join(LYRIC_DIR, _safe_key(key) + '.songid.json')
                if os.path.isfile(_sp0):
                    with open(_sp0, 'r', encoding='utf-8') as _spf:
                        _sd0 = json.load(_spf)
                    if _sd0 and _sd0.get('matched') and _sd0.get('title'):
                        _sid_q = str(_sd0['title']).strip()
            except Exception:
                pass
            ttl0 = str(item.get('title') or item.get('search_title') or '')
            m_bk = re.search(r'《([^》]{2,30})》', ttl0)
            q = _sid_q or (m_bk.group(1) if m_bk else re.sub(r'[【\[].*?[】\]]', '', ttl0)[:20].strip())
        pv = search_orig_lrc_preview(q, dur=dur, prefer_live=_prefer_live, key=key)
        if not pv.get('ok'):
            return pv
        lrc_lines = pv['lines']
        match_label = pv['match']
        song_query = q

    if len(lrc_lines) < 4:
        return {'ok': False, 'error': '有效歌词行不足 4 行'}

    # 准备人声锚点：W21-L 若本曲已有逐字/逐句 ASR 缓存（任意语种）直接复用原语种锚点，
    # 不再强制重建中文 ASR（否则英文/日文歌会被误跑一遍 zh 识别，浪费时间/GPU 且锚点语种不对）。
    asr_res = None
    _has_cached_asr = False
    try:
        _chars0 = _lw_read_cached_chars(key, _it_dur(item) or dur)
        _has_cached_asr = len(_chars0) >= 30 or bool(_cached_asr_span_loose(key, dur))
    except Exception:
        try:
            _has_cached_asr = bool(_cached_asr_span_loose(key, dur))
        except Exception:
            _has_cached_asr = False
    if _has_cached_asr:
        asr_res = {'ok': True, 'from_cache': True, 'lang': 'cached', 'lines': [], 'chars': []}
    else:
        try:
            asr_res = _fast_local_asr(item, lang='zh', rebuild=False, max_sec=0, manual=True)
        except Exception as e:
            asr_res = {'ok': False, 'error': str(e)[:80]}
        need_run = (not asr_res or not asr_res.get('ok') or str(asr_res.get('lang') or '') != 'zh'
                    or len(asr_res.get('lines') or []) < 5)
        if need_run:
            try:
                asr_res = _fast_local_asr(item, lang='zh', rebuild=True, max_sec=0, manual=True)
            except Exception as e:
                asr_res = {'ok': False, 'error': str(e)[:100]}
            if not asr_res or not asr_res.get('ok'):
                return {'ok': False, 'error': '本曲中文人声锚点获取失败：%s（未请求听歌识曲）' % str((asr_res or {}).get('error') or '')[:90]}

    import lrc_retime as _lrt
    out = _lrt.retime_lines(item, lrc_lines, source='retime_song', match=match_label or ('原词重打轴：' + str(song_query or key)), allow_text_change=True)
    if out and out.get('ok') and out.get('lines'):
        out['source_name'] = '原词重打轴（中文人声锚点）'
        out['orig_song_query'] = str(song_query or '')
        out['match'] = match_label or out.get('match')
        try:
            _finalize_and_cache(key, out, dur, write=True)
        except Exception:
            pass
        try:
            _ml_log('lyric', '原词重打轴完成', detail='key=%s；不依赖识曲，用原词+本曲中文人声锚点重新打轴 %d 句；词源=%s' % (key, len(out['lines']), match_label))
        except Exception:
            pass
    out['elapsed_sec'] = round(time.time() - t0, 2)
    return out


def get_lyric_translation(item, lang=None, force=False):
    """返回 {'ok': True, 'trans': 与当前 _read_cache(key)['lines'] 严格等长, 'src': ..., 'lang': ...}。
    主要供 /api/lyrics_tr/<key>?lang=zh|en|ja|...；W14-L 多翻译员/多语种 + 每首备案。"""
    if not item:
        return {'ok': False, 'error': '曲目不存在', 'trans': [], 'src': ''}
    key = item.get('key') or item.get('bvid') or ''
    cur = _read_cache(key)
    if not cur or not cur.get('lines'):
        try:
            cur = get_lyrics(item, src='auto', force=False)
        except Exception:
            cur = None
    lines = (cur or {}).get('lines') or []
    if not lines:
        return {'ok': True, 'trans': [], 'src': ''}

    # W14-L：多语种/多翻译员主路径（网易云 tlyric 动态多候选 + B站AI + 机器翻译；缓存 ver=3；写 ml_record 备案）
    try:
        import lyric_translate_multi as _ltm
        _r_multi = _ltm.get_or_translate(item, key, cur, lines, lang or 'zh', force=bool(force))
        if isinstance(_r_multi, dict) and _r_multi.get('ok') and isinstance(_r_multi.get('trans'), list):
            return _r_multi
    except Exception as _e_multi:
        try:
            app.log('multi translation fallback:', repr(_e_multi)[:120])
        except Exception:
            pass

    lh = _lines_text_hash(lines)
    cp = _trans_cache_path(key)
    try:
        if os.path.isfile(cp):
            with open(cp, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if (d.get('ver') == 2 and d.get('lines_hash') == lh
                    and isinstance(d.get('trans'), list) and len(d['trans']) == len(lines)):
                return {'ok': True, 'trans': d['trans'], 'src': d.get('src') or ''}
    except Exception:
        pass

    def _save_tr(out):
        try:
            tmp_w = cp + '.tmp.%d' % os.getpid()
            with open(tmp_w, 'w', encoding='utf-8') as wf:
                json.dump(dict(out, ver=2, lines_hash=lh, ts=time.time()), wf, ensure_ascii=False)
            os.replace(tmp_w, cp)
            _ml_art('translation', key, str((cur or {}).get('match') or key), [cp],
                    lines_count=len(out.get('trans') or []), extra={'source': out.get('src') or '', 'label': '歌词翻译'})
            _ml_log('lyric', '歌词翻译生成', detail='生成翻译并保存本地缓存：%s（来源=%s，%d 行）' % (
                cp, out.get('src') or '原文即中文', len(out.get('trans') or [])), files=[cp])
        except Exception:
            pass

    # 原歌词本身主要是中文（且无日语假名）→ 返回全 ''
    kst = _lrc_kana_stats(lines)
    if kst['kana_lines'] < 2 and kst['han_chars'] >= 10:
        out = {'ok': True, 'trans': [''] * len(lines), 'src': ''}
        _save_tr(out)
        return out

    trans = [''] * len(lines)
    src_lbl = ''
    sid = _find_netease_song_id_for(item, cur, key)
    if sid:
        tr_lrc = ne_lyric_tr(sid)
        tr_lines = _clean_tr_lines(tr_lrc)
        if tr_lines:
            orig_lrc = ne_lyric(sid)
            lrc_lines = parse_lrc(orig_lrc) if orig_lrc else []
            jf = (cur or {}).get('ja_fit') or {}
            off_v = float(jf.get('offset') or (cur or {}).get('auto_offset') or 0.0) if (cur or {}).get('ja_matched') else 0.0
            sc_v = float(jf.get('scale') or 1.0) if (cur or {}).get('ja_matched') else 1.0
            t_mapped = _map_tlyric_to_lines(lines, lrc_lines, tr_lines, song_offset=off_v, song_scale=sc_v)
            if len(t_mapped) == len(lines) and any(x.strip() for x in t_mapped):
                trans = t_mapped
                src_lbl = '网易云翻译'

    if not src_lbl:
        # 回退 B 站 AI 翻译轨（mode='translate'，ai_type==1）：每条译文行只归属重叠最大的那一行原词，绝不跨行重复/串行
        try:
            sub = _fetch_bili_subtitle(item, 'translate')
        except Exception:
            sub = None
        sl = (sub or {}).get('lines') or []
        if sl and sub and (sub.get('ai_type') == 1 or sub.get('lan')):
            tr_items = []
            for x in sl:
                if isinstance(x, (list, tuple)) and len(x) >= 2:
                    try:
                        t0 = float(x[0])
                        t1 = float(x[2]) if len(x) > 2 and x[2] else t0 + 4.0
                    except Exception:
                        continue
                    tx = str(x[1] or '').strip()
                    if tx:
                        tr_items.append([t0, max(t0 + 0.5, t1), tx])
            assigned = [[] for _ in range(len(lines))]
            for t0, t1, tx in tr_items:
                best_i, best_ov = -1, 0.2
                for i, x in enumerate(lines):
                    try:
                        l0 = float(x[0])
                        raw_end = float(x[2]) if len(x) > 2 and x[2] else 0.0
                        next_l = float(lines[i + 1][0]) if i + 1 < len(lines) else l0 + 4.5
                    except Exception:
                        continue
                    l1 = raw_end if raw_end > l0 + 0.2 else (next_l if next_l > l0 + 0.2 else l0 + 4.0)
                    l1 = min(max(l1, l0 + 1.0), next_l if next_l > l0 + 0.5 else l1)
                    ov = min(l1, t1) - max(l0, t0)
                    if ov > best_ov:
                        best_ov = ov
                        best_i = i
                if best_i >= 0:
                    assigned[best_i].append((t0, tx))
            for i in range(len(lines)):
                if assigned[i]:
                    assigned[i].sort(key=lambda z: z[0])
                    trans[i] = ' '.join(x[1] for x in assigned[i]).strip()
            if any(x.strip() for x in trans):
                src_lbl = 'B站 AI 翻译'

    out = {'ok': True, 'trans': trans, 'src': src_lbl}
    _save_tr(out)
    return out

# ----------------------------------------------------------------------------
# 对外入口包装：统一拼音同步、缓存错配自检、日语原曲恢复、无歌词时本地 ASR 兜底
# ----------------------------------------------------------------------------
def _fallback_align_without_asr(item, mode='align', src='auto', q=''):
    """本地 ASR 未部署时手动对轴入口的保底工作流：不拉 ASR 子进程，走曲库原词 + 纯算法包络对轴。"""
    key = item.get('key') or item.get('bvid') or ''
    name = str(item.get('title') or key)
    dur = _it_dur(item)
    reason = _local_asr_block_reason() or '本地识别暂不可用'
    cur = None if q else _read_cache(key)
    if not cur or not cur.get('ok') or not cur.get('lines'):
        try:
            cur = get_lyrics(item, src=src or 'auto', q=q, force=False)
        except Exception:
            cur = None
    if cur and cur.get('source') == 'instrumental':
        cur = dict(cur)
        cur['align_note'] = '纯音乐无需本地识别对轴'
        _job_set(key, name=name, stage='纯音乐无需对轴', pct=100, done=True, error='')
        return cur
    if cur and cur.get('lines'):
        cur = dict(cur)
        try:
            nl, off, note, ok_v = unified_lyric_align(cur['lines'], item, dur, aggressive=False)
        except Exception as e:
            app.log('fallback align without asr err:', repr(e)[:80])
            nl, off, note = cur.get('lines'), 0.0, ''
        if nl:
            cur['lines'] = nl
            cur['auto_offset'] = off
            cur['manual_aligned'] = True
            cur['linewise_aligned'] = False
            cur['linewise_pending'] = False
            cur['asr_unavailable'] = True
            cur['align_note'] = ((note + '；') if note else '') + '未安装本地识别组件，已回退纯音频包络自动对轴（可在「✨ AI引擎」安装后体验精准人声对轴）'
            cur['lyric_ver'] = LYRIC_CACHE_VER
            cur['key'] = key
            cur['cached'] = False
            cur.update(_lines_time_info(cur, dur))
            _ensure_phonetics_synced(cur)
            try:
                _write_cache(key, dict(cur, cached=False))
            except Exception:
                pass
            _job_set(key, name=name, stage='已用音频包络对轴（未装本地识别）', pct=100, done=True, error='')
            return cur
    _job_set(key, name=name, stage='本地识别未部署', pct=0, done=True, error=reason)
    return {'ok': False, 'key': key, 'error': reason + '；当前也未能从曲库匹配到可回退的歌词'}


def _align_current_lyric_v21_impl(item, src='auto', q='', lang=None, rebuild=False):
    """「立即自动对轴」：优先按原词逐句人声对齐（结合全曲 chars），词不对/无原词时用本机 GPU ASR 重建时间轴。"""
    if not item:
        return {'ok': False, 'error': '曲目不存在'}
    key = item.get('key') or item.get('bvid') or ''
    dur = _it_dur(item)
    lang_req = (str(lang or '').strip().lower() or None)
    if lang_req == 'auto':
        lang_req = None

    # 纯音乐字幕直接返回（除非用户显式强制 lang 或 rebuild）
    cur = None if (rebuild or q) else _read_cache(key)
    if cur and cur.get('source') == 'instrumental' and not lang_req and not rebuild:
        cur = dict(cur)
        _ensure_phonetics_synced(cur)
        cur['align_note'] = '纯音乐字幕无需自动对轴'
        return cur
    if _local_asr_block_reason():
        return _fallback_align_without_asr(item, mode='align', src=src or 'auto', q=q)

    # 自动模式下若发现缓存/默认源是「日语歌配纯中文词」，交给语种一致性修复
    if (src or 'auto') == 'auto' and not q and lang_req is None:
        if cur and cur.get('ok') and cur.get('lines') and not cur.get('lang_checked') and _need_lang_check(item, cur, q, allow_net=True):
            fixed = None
            try:
                probe = _quick_lang_probe(item, max_sec=32)
                if probe and probe.get('lang') == 'ja' and int(probe.get('kana_cnt') or 0) >= 2:
                    fixed = _recover_japanese_lyrics(item, probe=probe)
            except Exception as e:
                app.log('align ja fix err:', repr(e)[:80])
            if fixed and fixed.get('lines'):
                fixed['manual_aligned'] = True
                return _finalize_and_cache(key, fixed, dur)
            if not fixed and cur:
                cc = dict(cur)
                cc['lang_checked'] = True
                try:
                    _write_cache(key, cc)
                except Exception:
                    pass

    # rebuild=True 且没词时先走 get_lyrics(force=True) 拿一份原词再对轴
    if rebuild and (not cur or not cur.get('lines')):
        try:
            cur = get_lyrics(item, src=src or 'auto', q=q, force=False)
            if cur and cur.get('lines') and cur.get('source') in _LRC_SRC_SET and lang_req is None:
                # get_lyrics 已可能给出合格歌词/日语原曲套用结果，若 rebuild 则继续走 _align_or_rebuild_impl 强制重对
                pass
        except Exception:
            pass

    res = _align_or_rebuild_impl(item, mode='align', src=src or 'auto', q=q, lang=lang_req, rebuild=bool(rebuild))
    if res.get('lines'):
        _ensure_phonetics_synced(res)
    return res


def align_current_lyric(item, src='auto', q='', lang=None, rebuild=False):
    """「立即自动对轴」对外入口（附加监控日志与成果索引记录，异常原样抛出）。"""
    t0 = time.time()
    key0 = (item or {}).get('key') or (item or {}).get('bvid') or ''
    title0 = str((item or {}).get('title') or key0)
    try:
        res = _align_current_lyric_v21_impl(item, src=src, q=q, lang=lang, rebuild=rebuild)
    except Exception as e:
        _ml_log('lyric', '立即自动对轴', detail='「%s」对轴异常：%s' % (title0, str(e)[:120]),
                duration_ms=(time.time() - t0) * 1000.0, status='error')
        raise
    try:
        lines = ((res or {}).get('lines') or []) if isinstance(res, dict) else []
        cp = _cache_path(key0)
        fps = [cp] if (lines and os.path.isfile(cp)) else []
        if lines:
            _ml_art('lyric', key0, str((res or {}).get('match') or title0), [cp], lines_count=len(lines),
                    extra={'source': (res or {}).get('source') or '', 'label': '自动对轴歌词',
                           'manual_aligned': bool((res or {}).get('manual_aligned'))})
        err_s = str(res.get('error') or '')[:80] if isinstance(res, dict) else ''
        _ml_log('lyric', '立即自动对轴',
                detail='「%s」来源=%s，行数=%d，偏移=%s，手动标记=%s%s' % (
                    title0, (res.get('source') or src) if isinstance(res, dict) else src, len(lines),
                    res.get('auto_offset', '-') if isinstance(res, dict) else '-',
                    bool(res.get('manual_aligned')) if isinstance(res, dict) else False,
                    ('；备注：' + err_s) if err_s else ''),
                duration_ms=(time.time() - t0) * 1000.0, files=fps, status=('ok' if lines else 'error'))
    except Exception:
        pass
    return res


def _linewise_align_current_v21_impl(item, q='', lang=None, rebuild=False):
    """前端「逐句打轴」入口：支持 lang 指定语种、rebuild 强制重对齐；找不到匹配原词时返回本机真实 ASR 歌词。"""
    if not item:
        return {'ok': False, 'error': '曲目不存在'}
    key = item.get('key') or item.get('bvid') or ''
    dur = _it_dur(item)
    lang_req = (str(lang or '').strip().lower() or None)
    if lang_req == 'auto':
        lang_req = None
    cur = None if (rebuild or q) else _read_cache(key)
    if cur and cur.get('source') == 'instrumental' and not lang_req:
        cur = dict(cur)
        _ensure_phonetics_synced(cur)
        cur['align_note'] = '纯音乐曲目无需逐句打轴'
        return cur
    if _local_asr_block_reason():
        return _fallback_align_without_asr(item, mode='linewise', src='auto', q=q)
    res = _align_or_rebuild_impl(item, mode='linewise', src='auto', q=q, lang=lang_req, rebuild=bool(rebuild))
    if res.get('lines'):
        _ensure_phonetics_synced(res)
    return res


def linewise_align_current(item, q='', lang=None, rebuild=False):
    """「逐句打轴」对外入口（附加监控日志与成果索引记录，异常原样抛出）。"""
    t0 = time.time()
    key0 = (item or {}).get('key') or (item or {}).get('bvid') or ''
    title0 = str((item or {}).get('title') or key0)
    try:
        res = _linewise_align_current_v21_impl(item, q=q, lang=lang, rebuild=rebuild)
    except Exception as e:
        _ml_log('lyric', '逐句打轴', detail='「%s」逐句打轴异常：%s' % (title0, str(e)[:120]),
                duration_ms=(time.time() - t0) * 1000.0, status='error')
        raise
    try:
        lines = (res.get('lines') or []) if isinstance(res, dict) else []
        cp = _cache_path(key0)
        fps = [cp] if (lines and os.path.isfile(cp)) else []
        if lines:
            _ml_art('lyric', key0, str(res.get('match') or title0), [cp], lines_count=len(lines),
                    extra={'source': res.get('source') or '', 'label': '逐句打轴歌词',
                           'manual_aligned': bool(res.get('manual_aligned'))})
        err_s = str(res.get('error') or '')[:80] if isinstance(res, dict) else ''
        _ml_log('lyric', '逐句打轴',
                detail='「%s」来源=%s，行数=%d，逐句对齐=%s，重建=%s%s' % (
                    title0, (res.get('source') or '-') if isinstance(res, dict) else '-', len(lines),
                    bool(res.get('linewise_aligned')) if isinstance(res, dict) else False, bool(rebuild),
                    ('；备注：' + err_s) if err_s else ''),
                duration_ms=(time.time() - t0) * 1000.0, files=fps, status=('ok' if lines else 'error'))
    except Exception:
        pass
    return res


def get_lyric_by_candidate(item, pid, cid, q=''):
    """手动选候选版本歌词：保留原有候选匹配/手动对轴逻辑，出口确保 phonetics 与 lines 严格同步并记录 song_id。"""
    res = _get_lyric_by_candidate_core(item, pid, cid, q=q)
    if isinstance(res, dict) and res.get('lines'):
        if (pid or '').strip().lower() == 'netease' and cid:
            res.setdefault('song_id', int(cid) if str(cid).isdigit() else cid)
            try:
                _write_cache(res.get('key') or '', dict(res, cached=False))
            except Exception:
                pass
        res['cached'] = False
        _ensure_phonetics_synced(res)
        _attach_cached_trans(res.get('key') or '', res)
    try:
        key_c = str((res or {}).get('key') or (item or {}).get('key') or '')
        lines_c = ((res or {}).get('lines') or []) if isinstance(res, dict) else []
        cp_c = _cache_path(key_c) if key_c else ''
        title_c = str((res or {}).get('match') or (item or {}).get('title') or key_c)
        if lines_c and cp_c:
            _ml_art('lyric', key_c, title_c, [cp_c], lines_count=len(lines_c),
                    extra={'source': pid, 'label': '手动选源歌词', 'candidate': str(cid)})
        _ml_log('lyric', '手动选源换歌词',
                detail='「%s」手动选择源=%s 候选=%s：%s' % (title_c, pid, cid, '成功 %d 行' % len(lines_c) if lines_c else '失败 ' + str((res or {}).get('error') or '')[:80]),
                files=([cp_c] if (lines_c and cp_c and os.path.isfile(cp_c)) else []),
                status=('ok' if lines_c else 'error'))
    except Exception:
        pass
    return res


def get_lyrics(item, src='auto', q=None, force=False, probe=False, manual_override=False):
    """统一歌词入口（W53：manual_override=True 表示用户手动点击生成/选源：可绕过固化锁返回新歌词供当前会话显示，
    但绝不覆盖已固化/手动对轴缓存；固化缓存原样保留，下次重播仍命中原固化歌词；仅再次手动「固化」才覆盖）。"""
    if not manual_override:
        return _get_lyrics_inner(item, src=src, q=q, force=force, probe=probe)
    key = ''
    try:
        key = str((item or {}).get('key') or (item or {}).get('bvid') or '')
    except Exception:
        key = ''
    was_solid = False
    if key:
        try:
            was_solid = _is_solidified_cache(_read_cache(key))
        except Exception:
            was_solid = False
        manual_override_enter(key)
    try:
        res = _get_lyrics_inner(item, src=src, q=q, force=force, probe=probe)
    finally:
        if key:
            manual_override_exit(key)
    if isinstance(res, dict):
        res = dict(res)
        res['manual_override'] = True
        if was_solid:
            res['solidified_preserved'] = True
    return res


def _get_lyrics_inner(item, src='auto', q=None, force=False, probe=False):
    """统一歌词入口：注音同步、自动模式下日语错配拦截、无匹配 LRC 时本地 GPU ASR 兜底、附已有缓存译文。"""
    t0 = time.time()
    if not item:
        return {'ok': False, 'error': '曲目不存在'}
    key = item.get('key') or item.get('bvid') or ''
    src_n = (src or 'auto').lower()
    q_s = (q or '').strip()
    dur = _it_dur(item)
    if probe:
        # W79-LyrTool：歌词工具面板纯探测入口——只查可用性与候选信息，绝不写缓存、绝不改当前播放歌词
        if src_n == 'list':
            ids = None
        else:
            ids = [x for x in src_n.split(',') if x in PROVIDER_MAP]
            if not ids:
                return {'ok': False, 'error': '未知探测源：' + str(src), 'sources': []}
        return probe_sources(item, q_s, only=ids, manual=True)

    # 列表探测 / 多选源 / 手动指定源：走原核心逻辑，出口统一注音同步
    if src_n == 'list' or ',' in src_n or (src_n != 'auto' and src_n in PROVIDER_MAP):
        res = _get_lyrics_core(item, src=src, q=q, force=force)
        if isinstance(res, dict) and res.get('lines'):
            res = _ensure_phonetics_synced(res)
            _attach_cached_trans(key, res)
        return res

    # ---- 自动模式：W13 多歌手/多歌曲混剪（Mashup / Remix / 梦幻联动）优先走 mashup_lyric ----
    # 短/中时长多歌混剪：命中已生成混剪缓存直接返回（0 计算）；否则按原词抽取+逐字人声锚点打轴生成；
    # 超长/串烧合集仍走 long_mix（should_take_precedence 负责分工）；失败返回 None 回落原流程。
    if src_n == 'auto' and not q_s:
        try:
            import mashup_lyric as _mm_ly
            if _mm_ly.is_mashup_candidate(item) and _mm_ly.should_take_precedence(item):
                _cur_mm = _read_cache(key) if not force else None
                if (not force and isinstance(_cur_mm, dict) and _cur_mm.get('ok') and _cur_mm.get('lines')
                        and _cur_mm.get('mashup') and (_cur_mm.get('mashup_done') or _cur_mm.get('smart_verified'))
                        and _cur_mm.get('lyric_ver') == LYRIC_CACHE_VER):
                    _out_mm = dict(_cur_mm)
                    _out_mm['cached'] = True
                    _out_mm['key'] = key
                    _ensure_phonetics_synced(_out_mm)
                    _attach_cached_trans(key, _out_mm)
                    return _out_mm
                _keep_other = bool(isinstance(_cur_mm, dict) and _cur_mm.get('ok') and _cur_mm.get('lines')
                                   and str(_cur_mm.get('source') or '') not in ('asr_local', 'asr', 'smart_mix', 'mashup'))
                if force or not _keep_other:
                    _mm_res = _mm_ly.generate_for_item(item, asr=None, force=bool(force))
                    if isinstance(_mm_res, dict) and _mm_res.get('ok') and _mm_res.get('lines'):
                        _mm_res['took'] = round(time.time() - t0, 2)
                        _mm_res.pop('phon_ver', None)
                        _ensure_phonetics_synced(_mm_res)
                        _attach_cached_trans(key, _mm_res)
                        return _mm_res
        except Exception as _e_mm_ly:
            try:
                app.log('mashup get_lyrics err:', repr(_e_mm_ly)[:100])
            except Exception:
                pass

    # ---- 自动模式 ----
    # 1) 非 force 且无自定义 q：检查现有正式缓存是否错配（如 MMD 被按角色标签配了中文《北斗》）
    if not force and not q_s:
        cached = _read_cache(key)
        if cached and cached.get('ok') and cached.get('lines') and cached.get('lyric_ver') == LYRIC_CACHE_VER:
            if not cached.get('lang_checked') and _need_lang_check(item, cached, q_s, allow_net=False):
                fixed = None
                try:
                    probe = _quick_lang_probe(item, max_sec=32)
                    if probe and probe.get('ok') and probe.get('lang') == 'ja' and int(probe.get('kana_cnt') or 0) >= 2:
                        fixed = _recover_japanese_lyrics(item, probe=probe)
                except Exception as e:
                    app.log('cache ja check err:', repr(e)[:100])
                if fixed and fixed.get('lines'):
                    out = _finalize_and_cache(key, fixed, dur, write=True)
                    out['cached'] = False
                    out['took'] = round(time.time() - t0, 2)
                    return out
                # 探测后确认不是日语（或未能修复）：打标 lang_checked 避免每次读缓存都重复跑 3 秒探测
                cc = dict(cached)
                cc['lang_checked'] = True
                _ensure_phonetics_synced(cc)
                try:
                    _write_cache(key, cc)
                except Exception:
                    pass
            if cached.get('source') == 'asr_local' and cached.get('ok_v_cache', True) is not False:
                # 本地 ASR 兜底缓存直接返回，避免核心缓存校验反复重跑
                out = dict(cached)
                out['cached'] = True
                out['key'] = key
                _ensure_phonetics_synced(out)
                _attach_cached_trans(key, out)
                return out

    # 2) force=True（强制重建）且条目本身有强日语线索时，先跑 32s 语种探测，确认日语直接找原版日语 LRC，
    #    避免核心自动匹配又按标题/角色标签选出中文二创 LRC 浪费 15 秒。
    if force and not q_s and _has_strong_ja_item_hint(item):
        try:
            probe = _quick_lang_probe(item, max_sec=32)
            if probe and probe.get('ok') and probe.get('lang') == 'ja' and int(probe.get('kana_cnt') or 0) >= 2:
                fixed = _recover_japanese_lyrics(item, probe=probe)
                if fixed and fixed.get('lines'):
                    out = _finalize_and_cache(key, fixed, dur, write=True)
                    out['cached'] = False
                    out['took'] = round(time.time() - t0, 2)
                    return out
        except Exception as e:
            app.log('force ja precheck err:', repr(e)[:100])

    # 3) 常规自动匹配（原核心：B站字幕/云字幕/多平台 LRC 横向择优）
    res = _get_lyrics_core(item, src='auto', q=q, force=force)
    res = res if isinstance(res, dict) else {'ok': False, 'error': '歌词获取失败'}

    # 4) 对 auto 匹配结果做语种复核（仅可疑纯中文词触发 32s 探测）
    if not q_s and res.get('ok') and res.get('lines') and not res.get('lang_checked'):
        if _need_lang_check(item, res, q_s, allow_net=True):
            fixed = None
            try:
                probe = _quick_lang_probe(item, max_sec=32)
                if probe and probe.get('ok') and probe.get('lang') == 'ja' and int(probe.get('kana_cnt') or 0) >= 2:
                    fixed = _recover_japanese_lyrics(item, probe=probe)
            except Exception as e:
                app.log('post match ja check err:', repr(e)[:100])
            if fixed and fixed.get('lines'):
                out = _finalize_and_cache(key, fixed, dur, write=True)
                out['cached'] = False
                out['took'] = round(time.time() - t0, 2)
                return out
            res['lang_checked'] = True

    # 5) B站字幕太少或曲库无匹配 LRC（或结果不合格）时：用 _fast_local_asr 本机 GPU 全曲识别兜底，保证有歌词显示
    inst_like = _is_instrumental_like(item) and not _is_karaoke_bgm(item)
    got_lrc = bool(res.get('ok') and res.get('source') in _LRC_SRC_SET and res.get('time_ok'))
    if not q_s and not inst_like and not got_lrc:
        cur_n = len(res.get('lines') or []) if res.get('ok') else 0
        need_asr_fb = (
            not res.get('ok') or not res.get('lines') or cur_n < 4
            or (res.get('source') == 'bilibili' and cur_n < 8)
            or (dur and dur <= 45 and res.get('source') in ('bilibili', 'bcut', 'asr'))
        )
        if need_asr_fb:
            try:
                ar = _fast_local_asr(item, lang=None, rebuild=bool(force and not res.get('lines')), manual=False)
                if isinstance(ar, dict) and ar.get('pending'):
                    res['asr_pending'] = True
                    res['asr_note'] = str(ar.get('error') or '')
                if ar.get('ok') and ar.get('lines'):
                    asr_out = _asr_lyric_result(item, ar, lang_lbl=str(ar.get('lang') or ''))
                    asr_n = len(asr_out.get('lines') or [])
                    if asr_n >= 3 and (not res.get('ok') or asr_n >= min(cur_n, 8) or cur_n < 4):
                        # 若本地识别本身是日语且当时还没套原曲 LRC，再尝试一次日语原曲套用
                        if asr_out.get('asr_lang') == 'ja' and len(asr_out['lines']) >= 4:
                            try:
                                ja_l = _recover_japanese_lyrics(item, fit_asr=ar)
                                if ja_l and ja_l.get('lines'):
                                    ja_l['lyric_ver'] = LYRIC_CACHE_VER
                                    ja_l['key'] = key
                                    _ensure_phonetics_synced(ja_l)
                                    _write_cache(key, dict(ja_l, cached=False))
                                    ja_l['cached'] = False
                                    ja_l['took'] = round(time.time() - t0, 2)
                                    return ja_l
                            except Exception:
                                pass
                        asr_out.update({'lyric_ver': LYRIC_CACHE_VER, 'key': key, 'took': round(time.time() - t0, 2)})
                        _ensure_phonetics_synced(asr_out)
                        _write_cache(key, dict(asr_out, cached=False))
                        asr_out['cached'] = False
                        return asr_out
            except Exception as e:
                app.log('local asr fallback err:', repr(e)[:100])

    res['lyric_ver'] = LYRIC_CACHE_VER
    res['key'] = key
    _ensure_phonetics_synced(res)
    _attach_cached_trans(key, res)
    if not q_s and res.get('ok') and res.get('lines') and not res.get('cloud_pending') and not res.get('timeline_suspect'):
        try:
            _write_cache(key, dict(res, cached=False))
        except Exception:
            pass
    # 俄语标题原曲若默认匹配到中文翻译词：自动重建「俄文原词+罗马注音为主、中文作对照」（纯 LRC HTTP，不跑 GPU）
    try:
        _ttl0 = str(item.get('search_title') or item.get('title') or '')
        if src == 'auto' and not q_s and res.get('ok') and isinstance(res.get('lines'), list) and not res.get('orig_tr_pair'):
            _is_ru_ttl = bool(re.search(r'[\u0400-\u04ff]{3,}', _ttl0))
            _asr_gib = False
            if res.get('source') in ('asr_local', 'asr', 'bcut'):
                # 若返回词大多是拉丁字母而本地 ASR 缓存存在西里尔行，说明俄语被听成了英文假词
                _lat = sum(1 for _x in res['lines'] if len(_x) > 1 and re.search(r'[A-Za-z]{3,}', str(_x[1])))
                if _lat >= 3 and _orig_tr_has_cyr_asr_cache(_safe_key(key)):
                    _asr_gib = True
            if _is_ru_ttl or _asr_gib:
                _cjk_l = sum(1 for _x in res['lines'] if len(_x) > 1 and len(re.findall(r'[\u4e00-\u9fff]', str(_x[1]))) >= 3)
                _cyr_l = sum(1 for _x in res['lines'] if len(_x) > 1 and re.search(r'[\u0400-\u04ff]', str(_x[1])))
                if _cjk_l >= 4 and _cyr_l < max(2, int(len(res['lines']) * 0.25)):
                    _ru_b = build_orig_translation_lyrics(item, script='ru', cur_res=res, auto=True)
                    if isinstance(_ru_b, dict) and _ru_b.get('ok') and isinstance(_ru_b.get('res'), dict):
                        res = _ru_b['res']
    except Exception:
        pass
    return res
