#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""playlist_llm_router.py —— W93-C 串烧/长视频「简介+评论区歌单」LLM 定序工作流。

针对 W92 根因 R1：评论区/简介歌单只有「歌曲顺序」没有「时间轴」
  → 旧流程（ordered 模式）把歌单名按 name_cursor 顺序发给 ASR 聚类段，
    段边界与歌单错位时整段歌名塌方（弹幕名/错名 → 段级选源必失败）。

本模块的工作流（在 long_mix_lyric._init_playlist 的 ordered 分支接线）：
  1. 采源：视频简介（item.desc / 只读 GET view API）+ 置顶/高赞评论（comments_cache 优先，
     缺失时可走 comments.list_comments 只读 GET，绝不写库）；
  2. 提取候选歌单：书名号（≥2 个）/「N. 歌名」编号行 / 换行或顿号分隔列表 / mm:ss 时间轴，
     统一弹幕吐槽过滤（与 compilation._PLAYLIST_CHATTER_RE 同口径）；
  3. ASR 分块：把 linewise_asr 证据按静音间隙切成 chunks（每块 start/end + 文本）；
  4. LLM 定序（单次调用、串行锁、1B 本地模型优先/云端兜底）：歌单 + chunk 摘要
     → JSON「chunk→歌名序号→置信度」；解析失败/超时回退纯启发式；
  5. 多重证据融合投票：LLM 映射 + 歌单位置比例先验 + ASR 文本歌名旁证；
     冲突时 ASR 旁证优先并降置信度；输出强制单调（歌单顺序不回跳）；
  6. 时间轴估计：每个映射歌的 start 用 ASR chunk 边界（段内多首按比例内插），
     未匹配歌在未覆盖区间按比例摊，输出 [[start, name], ...] 估计时间轴；
  7. 调用方把估计时间轴转成 timed 固定分段（build_timed_segments），
     段名即真实歌名 → 段级选源命中率显著提升（替代弹幕名/顺序错名）。

纪律：只读（GET / 本地缓存读）；不写 lyrics/ 缓存；LLM 结果只进内存与 stats；
无 ASR / 无歌单 / 低置信度时 ok=False，调用方保持旧 ordered 行为（零回归）。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

_LLM_CALL_LOCK = threading.Lock()   # 全局串行：一次只跑一个 LLM 任务
_LAST_LLM_INFO = {}

# ----------------------------------------------------------------------------
# 配置
# ----------------------------------------------------------------------------
CFG_DEFAULT = {
    'min_names': 3,            # 候选歌单少于该数不做定序（旧流程足够）
    'min_asr_lines': 8,        # ASR 证据行少于该值不做定序
    'chunk_gap_sec': 7.0,      # ASR 行间静音 > 该值 → 分块边界
    'chunk_max_sec': 95.0,     # 单块最大时长（超过则按块内最大间隙二分）
    'llm_providers': ('local_minicpm5_1b_q4', 'local_minicpm5_1b_q8', 'local_spark_1_7b',
                      'local_qwen35_2b', 'online_deepseek', 'online_ling'),
    'llm_timeout_sec': 150.0,
    'llm_max_tokens': 900,
    'min_conf': 0.35,          # 融合置信度低于该值 → 不升级（保持旧 ordered）
    'min_matched_frac': 0.5,   # 歌单匹配到 chunk 的比例低于该值 → 不升级
    'min_evidence_frac': 0.25, # 映射须有 LLM/ASR 旁证的 chunk 占比下限（纯位置先验不算证据）
    'min_asr_span_frac': 0.5,  # ASR 证据跨时长占视频比例下限（探测窗 ASR 无法估计全片时间轴）
    'asr_cache_dir': '',       # 缺省 = <bili_music>/lyrics
}
W93C_VERSION = 'w93c.1'

# ----------------------------------------------------------------------------
# 文本规整与歌单过滤（与 compilation.py 同口径，独立实现避免 import app）
# ----------------------------------------------------------------------------
_TS_RE = re.compile(r'(?<!\d)(\d{1,3}):(\d{2})(?::(\d{2}))?(?!\d)')
_NOISE_ITEM_RE = re.compile(
    r'(https?://|www\.|bilibili\.com|BV[0-9A-Za-z]{10}|关注|三连|点赞|投币|收藏|弹幕|up主|UP主|主播|封面|标题|歌单|合集|串烧)', re.I)
_PLAYLIST_JUNK_RE = re.compile(
    r'@|总结一下|视频总结|听歌识曲|课代表|传送门|请标注|歌词\s*[:：]|素材|模板|歌单模板|来源', re.I)
_PLAYLIST_CHATTER_RE = re.compile(
    r'(?:听过|看过|刷到|笑死|前排|沙发|打卡|考古|泪目|爷青回|dna\s*动|一响).{0,4}$|'
    r'听过\s*$|^第[一二三四五六七八九十\d]+首|'
    r'^[▶◀▼▲►]|^\s*TOP\s*\d+|第\s*\d+\s*[-~—]\s*\d+\s*名|'
    r'等级测试|统计规则|规则\s*[:：]?$|最佳\s*\d+|'
    r'没看懂|横线|歌好多|好像还听过|这是啥歌|什么情况', re.I)
_DANMU_LOOSE_RE = re.compile(
    r'(听过|刷到|来了|哈哈哈|好听|绝了|名场面|泪目|前面|第一首|第.{1,3}首|up主|横线|没看懂|破防|'
    r'取关|关注|主播|想要|^求|什么歌|啥歌|哪首|这是啥|什么情况|前奏|副歌|高潮)')
# W93-C：歌单 blob 里「整句人话」过滤（闲聊评论、成员名单、主持人语气句不是歌名）
_SENTENCE_RE = re.compile(
    r'[。！？；]|现场|录音|修音|后期|存疑|拿不准|听出来|其实是|而且|不过|但是|所以|因为|觉得|感觉|'
    r'提名|圣诞节|预计|祝大|欢迎|以下为|补TAG|：|:|/')
_EMOJI_RE = re.compile(r'[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]')
_TS_FULL_RE = re.compile(r'^\s*\d{1,3}:\d{2}(?::\d{2})?\s*$')


def _blob_part_ok(s):
    """歌单 blob 项（编号行/分隔项）的 stricter 过滤：句式/表情/成员名单/纯时间戳一律不要。"""
    s = str(s or '').strip()
    if not s or not _name_ok(s):
        return False
    if _SENTENCE_RE.search(s) or _EMOJI_RE.search(s) or _TS_FULL_RE.match(s):
        return False
    if len(norm_name(s)) > 16:      # 真歌名（归一化）很少超过 16 字
        return False
    if re.search(r'[的了嘛吧呢啊呀哦]$', s):
        return False
    return True


def norm_name(s):
    return re.sub(r'[\W_]+', '', str(s or '').lower())


def _clean_name(s):
    s = str(s or '').strip()
    s = re.sub(r'https?://\S+', '', s)   # 先去 URL（再做 // → - 替换，避免 https:// 被改写成可透过滤网的形状）
    s = re.sub(r'^[\s\-–—|：:、·.]+', '', s)
    s = re.sub(r'^\d{1,3}\s*[.、)）:]\s*', '', s)
    s = re.sub(r'^\d{1,3}\s+(?=[\u4e00-\u9fff])', '', s)  # 「61 琵琶行」型序号前缀（仅中文歌名前）
    s = re.sub(r'\s*//\s*', ' - ', s)
    s = re.sub(r'\s+[-–—]\s+', ' - ', s)
    s = re.sub(r'[（(]\s*(?:cover|翻唱|原唱|live|Live|COVER)[^)）]*[)）]\s*$', '', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s.strip('《》「」『』【】[] \t\r\n-_|、，。')[:60]


def _sec_from_parts(a, b, c=None):
    try:
        if c is not None:
            return int(a) * 3600 + int(b) * 60 + int(c)
        return int(a) * 60 + int(b)
    except Exception:
        return -1


# W106：样板句/元信息（群星/如有侵权/删除/转载/歌手：…）不是歌名
_SAMPLE_BOILERPLATE_RE = re.compile(
    r'群星|如有侵权|侵删|立即删除|联系删除|告知.{0,4}删|删除\s*[】\]）)]|转载|搬运|原作者|原出处|'r'歌手\s*[:：]|作词\s*[:：]|作曲\s*[:：]|编曲\s*[:：]|制作人?\s*[:：]|混音\s*[:：]|母带\s*[:：]|'r'🎤|★|☆|^[\s\*＊#\-—_=~～【\[]+$|'r'(?:记得|请|欢迎|别忘了).{0,6}(?:关注|点赞|投币|收藏|三连)|一键三连|点赞|投币|收藏|关注|'r'歌曲版权|版权归|音乐版权|封面来源|素材来源|背景音乐|歌单整理|整理不易|'r'未经(?:授权|允许)|禁止转载|仅供(?:个人)?(?:学习|欣赏|试听)|此(?:视频|歌曲)仅供|'r'本(?:视频|歌曲).{0,8}(?:版权|归属|来源)|来源\s*[:：]|出品\s*[:：]|'r'^[\s\*＊].{0,12}删除\s*$|^\s*(?:PS|P\.S\.?|注|备注|声明|Tips?)\s*[:：]', re.I)


def _name_ok(nm):
    s = str(nm or '').strip()
    if not s or _NOISE_ITEM_RE.search(s) or _PLAYLIST_JUNK_RE.search(s):
        return False
    if _SAMPLE_BOILERPLATE_RE.search(s):
        return False
    if _PLAYLIST_CHATTER_RE.search(s):
        return False
    if not (1 <= len(norm_name(s)) <= 24):
        return False
    return True


# ----------------------------------------------------------------------------
# 1) 采源：简介 + 评论（只读）
# ----------------------------------------------------------------------------
def fetch_desc(item):
    desc = str((item or {}).get('desc') or (item or {}).get('description') or '')
    if desc.strip():
        return desc
    bvid = str((item or {}).get('bvid') or (item or {}).get('key') or '')
    if not re.fullmatch(r'BV[0-9A-Za-z]{10}', bvid):
        return ''
    try:  # 只读 GET 公开 view API（匿名，无 Cookie、不写任何库）
        url = ('https://api.bilibili.com/x/web-interface/view?bvid=%s' % urllib.parse.quote(bvid))
        req = urllib.request.Request(url, headers={
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)',
            'Referer': 'https://www.bilibili.com/video/%s' % bvid})
        with urllib.request.urlopen(req, timeout=10) as r:
            j = json.loads(r.read().decode('utf-8', 'replace'))
        if j.get('code') == 0:
            return str(((j.get('data') or {}).get('desc')) or '')
    except Exception:
        pass
    return ''


def _tolerant_json(path):
    """读缓存 JSON；坏文件（多余数据）用 raw_decode 尽量救出第一段。"""
    try:
        with open(path, 'r', encoding='utf-8') as f:
            raw = f.read()
        return json.loads(raw)
    except Exception:
        try:
            d, _ = json.JSONDecoder().raw_decode(raw)
            return d if isinstance(d, dict) else None
        except Exception:
            return None


def load_cached_comments(bvid, cache_dir=None):
    """只读 comments_cache（comments.py 既有缓存）；返回 [{msg, like, is_top}]，不发网络请求。"""
    d0 = cache_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'comments_cache')
    out = []
    try:
        for fn in sorted(os.listdir(d0)):
            if not fn.startswith(str(bvid) + '_list_hot'):
                continue
            j = _tolerant_json(os.path.join(d0, fn))
            if not isinstance(j, dict):
                continue
            for k in ('upper_top', 'top'):
                r = j.get(k)
                if isinstance(r, dict) and r.get('msg'):
                    out.append({'msg': str(r.get('msg')), 'like': int(r.get('like') or 0), 'is_top': True})
            for r in (j.get('replies') or []):
                if isinstance(r, dict) and r.get('msg'):
                    out.append({'msg': str(r.get('msg')), 'like': int(r.get('like') or 0),
                                'is_top': False})
    except Exception:
        pass
    out.sort(key=lambda x: (not x['is_top'], -x['like']))
    return out


def collect_sources(item, allow_comment_get=False):
    """返回 {'title','desc','comments':[{msg,like,is_top}]}。allow_comment_get=True 且缓存缺失时
    走 comments.list_comments（只读 GET，写入其自有缓存文件——与网页端共用，非歌词库）。"""
    item = item if isinstance(item, dict) else {}
    bvid = str(item.get('bvid') or item.get('key') or '')
    title = str(item.get('title') or item.get('search_title') or '')
    desc = fetch_desc(item)
    comments = load_cached_comments(bvid)
    if not comments and allow_comment_get:
        try:
            import comments as cmod
            cj = cmod.list_comments(item, sort='hot', pn=1)
            if isinstance(cj, dict) and cj.get('ok'):
                for k in ('upper_top', 'top'):
                    r = cj.get(k)
                    if isinstance(r, dict) and r.get('msg'):
                        comments.append({'msg': str(r['msg']), 'like': int(r.get('like') or 0), 'is_top': True})
                for r in (cj.get('replies') or []):
                    if r.get('msg'):
                        comments.append({'msg': str(r['msg']), 'like': int(r.get('like') or 0), 'is_top': False})
        except Exception:
            pass
    return {'title': title, 'desc': desc, 'comments': comments}


# ----------------------------------------------------------------------------
# 2) 候选歌单提取
# ----------------------------------------------------------------------------
def _extract_timed(text, total_dur=0):
    """『mm:ss 歌名』时间轴提取（与 compilation._extract_timed 同口径的精简版）。"""
    out = []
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
        if t < 0 or (total_dur and t >= total_dur + 10):
            continue
        name = _clean_name(line[:m.start()] + ' ' + line[m.end():])
        if not name or re.fullmatch(r'[\d\W_]+', name):
            name = _clean_name(line[:m.start()])
        if name and _name_ok(name):
            out.append((float(t), name))
    clean = []
    for t, n in out:
        if clean and t - clean[-1][0] < 8.0:
            continue
        clean.append((t, n))
    return clean if len(clean) >= 2 else []


_NUM_LINE_RE = re.compile(r'^\s*(?:\d{1,3}\s*[.、)）:．]|[①②③④⑤⑥⑦⑧⑨⑩])')


def _extract_names_blob(text, numbered_only=False):
    """从一段文本提取有序歌名。
    numbered_only=True（评论源）只认编号行——评论闲聊按行切开全是散文，绝不能当歌单。"""
    if not text:
        return []
    txt = str(text).strip().replace('：', ':').replace('﹕', ':')
    m = re.search(r'(?:歌单|曲目|歌曲列表|tracklist|收录)\s*[:]\s*([\s\S]+)$', txt, re.I)
    blob = m.group(1) if m else txt
    lines = [ln.strip() for ln in blob.splitlines() if ln.strip()]
    names, used_lines = [], 0
    for ln in lines:
        if _TS_RE.search(ln):
            continue
        ln2 = re.sub(r'^\s*\d{1,3}\s*[.、)）:]\s*', '', ln).strip()
        ln2 = _clean_name(ln2)
        if ln2 and _blob_part_ok(ln2):
            names.append(ln2)
            used_lines += 1
    if len(names) >= 3 and (not numbered_only or used_lines == len(lines)):
        # numbered_only：要求所有非空行都是编号行（纯编号列表才可信）
        return _dedup(names)
    if numbered_only:
        return []
    # 顿号/逗号/竖线/换行分隔（仅限简介：须有歌单头，否则简介散文/成员名单会被切开误认）
    if not m and not re.search(r'《[^《》]{1,40}》', blob):
        return []
    parts = re.split(r'[、，,；;|/／｜\n]+|《([^《》]{1,40})》', blob)
    cand, dropped = [], 0
    for p in parts:
        if p is None:  # 书名号捕获组为空占位
            continue
        cp = _clean_name(p)
        if not cp or _TS_RE.search(cp) or re.fullmatch(r'[\d\s.]+', cp):
            continue
        if not _blob_part_ok(cp):
            dropped += 1
            continue
        cand.append(cp)
    if dropped > len(cand):
        cand = []
    return _dedup(cand) if len(cand) >= 3 else []


def _dedup(names):
    out, seen = [], set()
    for n in names:
        k = norm_name(n)
        if k and k not in seen:
            seen.add(k)
            out.append(n)
    return out


def extract_songlist(title, desc, comments, total_dur=0):
    """汇总候选歌单。返回 {'names':[...], 'timed':[[t,name]...], 'sources':{...}}。
    书名号歌名（标题/简介，≥2 个）总是并入歌单头部候选。"""
    src = {'title_books': [], 'desc': [], 'comments': [], 'desc_timed': [], 'comment_timed': []}
    books = []
    for text in (title, desc):
        for b in re.findall(r'《([^《》]{1,40})》', str(text or '')):
            b = b.strip()
            if b and _name_ok(b):
                books.append(b)
    src['title_books'] = _dedup(books)
    timed = _extract_timed(desc, total_dur)
    if len(timed) >= 3:
        src['desc_timed'] = [[t, n] for t, n in timed]
    names = _extract_names_blob(desc)
    if len(names) >= 3:
        src['desc'] = names
    best_c_timed, best_c_names = [], []
    for c in (comments or [])[:24]:
        msg = c.get('msg') or ''
        if not msg or len(msg) < 8:
            continue
        t2 = _extract_timed(msg, total_dur)
        if len(t2) > len(best_c_timed):
            best_c_timed = t2
            best_c_timed_src = ('top' if c.get('is_top') else 'hot')
        n2 = _extract_names_blob(msg, numbered_only=True)
        if len(n2) > len(best_c_names):
            best_c_names = n2
            best_c_names_src = ('top' if c.get('is_top') else 'hot')
    src['comment_timed'] = [[t, n] for t, n in best_c_timed]
    src['comments'] = best_c_names
    src['comment_timed_src'] = best_c_timed_src if best_c_timed else ''
    src['comment_names_src'] = best_c_names_src if best_c_names else ''
    timed = src['desc_timed'] or src['comment_timed']
    if len(src['title_books']) >= 2:
        # 标题书名号歌单是 UP 主官方权威顺序：独占候选，避免简介套话/评论闲聊污染匹配率
        names = list(src['title_books'])
    elif len(timed) >= 3:
        # 有真实时间轴目录（mm:ss 歌名）→ 直接用（比估计时间轴可靠），无需 LLM
        names = _dedup([n for _t, n in timed])
    else:
        names = _dedup(src['desc'] + src['comments'])
    return {'names': names, 'timed': timed, 'sources': src}


# ----------------------------------------------------------------------------
# 3) ASR 分块（纯函数）
# ----------------------------------------------------------------------------
def load_cached_asr(item, cache_dir=None):
    """只读 linewise_asr 缓存 → [(t, text)]（diag_w92 同口径）。"""
    key = str((item or {}).get('key') or (item or {}).get('bvid') or '')
    if not key:
        return []
    d0 = cache_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lyrics')
    p = os.path.join(d0, key + '.linewise_asr.json')
    if not os.path.isfile(p):
        return []
    j = _tolerant_json(p)
    raw = (j.get('lines') if isinstance(j, dict) else None) or []
    ev = []
    for x in raw:
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        if isinstance(x[0], (int, float)) and isinstance(x[1], str):
            ev.append((float(x[0]), x[1]))
        elif isinstance(x[0], (int, float)) and isinstance(x[1], (int, float)) and len(x) >= 3 and isinstance(x[2], str):
            ev.append((float(x[0]), x[2]))
    ev.sort()
    return ev


def chunk_asr(asr_lines, dur=0.0, cfg=None):
    """把 [(t,text)] 按静音间隙切成块。返回 [{'start','end','n_lines','text'}]。"""
    c = dict(CFG_DEFAULT)
    if isinstance(cfg, dict):
        c.update(cfg)
    lines = sorted((float(t), str(x)) for t, x in (asr_lines or []) if str(x or '').strip())
    if not lines:
        return []
    blocks, cur = [], [lines[0]]
    for ln in lines[1:]:
        if ln[0] - cur[-1][0] > c['chunk_gap_sec']:
            blocks.append(cur)
            cur = [ln]
        else:
            cur.append(ln)
    blocks.append(cur)
    # 超长块：优先按最大间隙切；无有效间隙时按行数均匀切（避免病态碎片）
    def _split(blk, depth=0):
        span = blk[-1][0] - blk[0][0]
        if len(blk) < 4 or span <= c['chunk_max_sec'] or depth >= 2:
            return [blk]
        best_i, best_gap = 0, -1.0
        for i in range(1, len(blk)):
            gap = blk[i][0] - blk[i - 1][0]
            if gap > best_gap:
                best_gap, best_i = gap, i
        if best_gap >= 2.0:
            return _split(blk[:best_i], depth + 1) + _split(blk[best_i:], depth + 1)
        k = max(2, int(span / c['chunk_max_sec']) + 1)
        size = max(2, len(blk) // k)
        parts = [blk[i:i + size] for i in range(0, len(blk), size) if len(blk[i:i + size]) >= 2]
        if len(parts) < 2:
            return [blk]
        out = []
        for p in parts:
            out.extend(_split(p, depth + 1))
        return out
    out = []
    for blk in blocks:
        for sub in _split(blk):
            text = ' '.join(x.strip() for _t, x in sub if x.strip())
            out.append({'start': round(sub[0][0], 2), 'end': round(sub[-1][0] + 2.0, 2),
                        'n_lines': len(sub), 'text': text})
    return out


# ----------------------------------------------------------------------------
# 4) 启发式映射（纯函数兜底，无 LLM 时可用）
# ----------------------------------------------------------------------------
def _name_in_text(name, text):
    """歌名在 ASR 文本中的旁证（归一化包含或高相似子串）。返回 0~1。"""
    a, b = norm_name(name), norm_name(text)
    if len(a) < 2:
        return 0.0
    if a in b:
        return 1.0
    # 滑窗序列相似（歌名被唱进歌词/副歌的情况）
    step = max(1, len(a) // 3)
    best = 0.0
    import difflib
    for i in range(0, max(1, len(b) - len(a) + 1), step):
        r = difflib.SequenceMatcher(None, a, b[i:i + len(a)]).ratio()
        if r > best:
            best = r
    return best if best >= 0.75 else 0.0


def heuristic_map(names, chunks, dur=0.0):
    """纯启发式：歌单位置比例先验 + ASR 文本旁证，输出 {chunk_idx: (name_idx, score, ev)}。"""
    n, m = len(names), len(chunks)
    if not n or not m:
        return {}
    dur = dur or max(1.0, chunks[-1]['end'])
    scores = {}
    for ci, ch in enumerate(chunks):
        mid = (ch['start'] + ch['end']) / 2.0
        for ni, nm in enumerate(names):
            prior = 1.0 - min(1.0, abs((ni + 0.5) / n - mid / dur) * n * 1.2)
            hit = _name_in_text(nm, ch['text'])
            scores[(ci, ni)] = (prior, hit)
    # 贪心：每个 chunk 取 prior+hit*1.5 最高且保持单调的歌
    assign, ni0 = {}, 0
    for ci in range(m):
        best, bj = -1.0, None
        for ni in range(ni0, n):
            prior, hit = scores[(ci, ni)]
            v = prior + 1.5 * hit
            if v > best:
                best, bj = v, ni
        if bj is not None:
            assign[ci] = (bj, round(min(1.0, max(0.0, best / 2.5)), 2), ('asr_hit' if scores[(ci, bj)][1] > 0 else 'prior'))
            ni0 = bj
    return assign


# ----------------------------------------------------------------------------
# 5) LLM 定序（单次调用、串行、1B 本地优先）
# ----------------------------------------------------------------------------
def _resolve_provider(preferred=None):
    import llm_lyric_bridge as br
    order = [preferred] if preferred else list(CFG_DEFAULT['llm_providers'])
    for pid in order:
        try:
            st = br._profile_status(pid)
        except Exception:
            continue
        if isinstance(st, dict) and st.get('available'):
            return pid, br
    return None, br


def _chat_once(pid, br, system, user, cfg=None):
    c = dict(CFG_DEFAULT)
    if isinstance(cfg, dict):
        c.update(cfg)
    prof = br.PROFILES[pid]
    api_key = ''
    if prof.get('kind') == 'online' or pid == 'local_qwen4_35b':
        api_key, _src = br._resolve_key(prof)
        if not api_key:
            raise RuntimeError('missing api key for %s' % pid)
    url = str(prof.get('base_url')).rstrip('/') + '/chat/completions'
    body = {
        'model': str(prof.get('model') or 'local'),
        'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}],
        'temperature': 0.0, 'max_tokens': int(c['llm_max_tokens']), 'stream': False,
    }
    try:  # llama-server：关思考，稳定 JSON 输出
        body['chat_template_kwargs'] = {'enable_thinking': False}
    except Exception:
        pass
    hdr = {'Content-Type': 'application/json'}
    if api_key:
        hdr['Authorization'] = 'Bearer ' + api_key
    req = urllib.request.Request(url, data=json.dumps(body).encode('utf-8'), headers=hdr)
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=float(c['llm_timeout_sec'])) as r:
        j = json.loads(r.read().decode('utf-8', 'replace'))
    txt = str(((j.get('choices') or [{}])[0].get('message') or {}).get('content') or '')
    return txt, {'wall_sec': round(time.time() - t0, 2), 'usage': j.get('usage') or {}}


def _parse_llm_starts(txt, n_names, n_chunks):
    """解析 LLM {'starts':[{'song':歌序号1-based,'chunk':块序号,'conf':x}]} → 区间回填的 per-chunk 映射。
    starts 语义：每首歌从哪个 chunk 开始唱；两首歌起始块之间的 chunk 归前一首（单调回填）。"""
    txt = str(txt or '')
    m = re.search(r'\{[\s\S]*\}', txt)
    if not m:
        return {}
    try:
        j = json.loads(m.group(0))
    except Exception:
        try:
            j, _ = json.JSONDecoder().raw_decode(m.group(0))
        except Exception:
            return {}
    rows = j.get('starts') if isinstance(j, dict) else (j if isinstance(j, list) else None)
    starts = []
    if isinstance(rows, list):
        for r in rows:
            if not isinstance(r, dict):
                continue
            try:
                v = int(r.get('song', r.get('name', -1)))
                ci = int(r.get('chunk', r.get('block', -1)))
                conf = float(r.get('conf', r.get('confidence', 0.5)))
            except Exception:
                continue
            ni = (v - 1) if v >= 1 else v
            if 0 <= ni < n_names and 0 <= ci < n_chunks:
                starts.append((ci, ni, min(1.0, max(0.0, conf))))
    starts.sort()
    # 顺序偏置检测：1B 小模型常见退化——song i → chunk i 逐一对齐（根本没读内容）。
    # 该模式映射不可信：整组置信度压到 0.15 并标记，让融合投票自然降权。
    per_song = {}
    for ci, ni, conf in starts:
        per_song.setdefault(ni, []).append(ci)
    firsts = [min(per_song[ni]) for ni in sorted(per_song)]
    if len(firsts) >= 4 and all(c2 == k for k, c2 in enumerate(firsts)):
        starts = [(ci, ni, 0.15) for ci, ni, _conf in starts]
    # 单调回填：两首歌起始块之间的 chunk 归前一首
    out = {}
    for k, (ci, ni, conf) in enumerate(starts):
        nxt = starts[k + 1][0] if k + 1 < len(starts) else n_chunks
        for c2 in range(ci, min(nxt, n_chunks)):
            out[c2] = (ni, conf, 'llm')
    return out


def llm_map(names, chunks, cfg=None):
    """一次 LLM 调用：歌单 + chunk 摘要 → 「每首歌从哪个 chunk 开始」映射。失败返回 ({}, info)。"""
    global _LAST_LLM_INFO
    c = dict(CFG_DEFAULT)
    if isinstance(cfg, dict):
        c.update(cfg)
    pid, br = _resolve_provider()
    if not pid:
        _LAST_LLM_INFO = {'llm_used': False, 'note': 'no_available_provider'}
        return {}, _LAST_LLM_INFO
    name_lines = '\n'.join('%d. %s' % (i + 1, nm) for i, nm in enumerate(names))
    chunk_lines = []
    for i, ch in enumerate(chunks):
        tx = re.sub(r'\s+', ' ', ch['text'])[:60]
        chunk_lines.append('[块%d] %.0f-%.0f秒 %s' % (i, ch['start'], ch['end'], tx))
    system = ('你是音乐串烧整理助手。视频按歌单顺序播放，音频被切成若干 ASR 转写块。'
              '请判断歌单中每首歌从哪个块开始唱。输出 JSON：'
              '{"starts":[{"song":歌单序号(从1开始),"chunk":块序号,"conf":0到1}]}，'
              '每首歌一行，chunk 必须随 song 递增而不回跳。听不出对应关系时也要给出最可能的猜测并降低 conf。')
    user = ('歌单（按播放顺序，共%d首）：\n%s\n\nASR 转写块（按时间顺序，共%d块）：\n%s\n\n'
            '请输出 JSON starts（每首歌输出一行）。'
            % (len(names), name_lines, len(chunks), '\n'.join(chunk_lines)))
    try:
        with _LLM_CALL_LOCK:  # 一次一个任务（纪律：GPU ≤1/5，串行）
            txt, info = _chat_once(pid, br, system, user, cfg)
        mapping = _parse_llm_starts(txt, len(names), len(chunks))
        info.update({'llm_used': bool(mapping), 'provider': pid, 'parse_ok': bool(mapping),
                     'n_mapped_chunks': len(mapping)})
        _LAST_LLM_INFO = info
        return mapping, info
    except Exception as e:
        info = {'llm_used': False, 'provider': pid, 'error': '%s: %s' % (e.__class__.__name__, str(e)[:120])}
        _LAST_LLM_INFO = info
        return {}, info


# ----------------------------------------------------------------------------
# 6) 融合投票（LLM + 位置先验 + ASR 旁证；冲突时 ASR 优先并降置信度）
# ----------------------------------------------------------------------------
def fuse(names, chunks, llm_assign, heur_assign, dur=0.0):
    """输出 assignment {chunk_idx: (name_idx, conf, evidence)}（强制单调）。"""
    n, m = len(names), len(chunks)
    if not n or not m:
        return {}
    dur = dur or max(1.0, chunks[-1]['end'])
    asr_hit = {}
    for ci, ch in enumerate(chunks):
        for ni in range(n):
            h = _name_in_text(names[ni], ch['text'])
            if h > 0:
                asr_hit[(ci, ni)] = h
    # 组合分数
    cand = {}
    for ci in range(m):
        opts = {}
        for src, w in ((llm_assign, 1.0), (heur_assign, 0.55)):
            a = (src or {}).get(ci)
            if not a:
                continue
            ni, conf, ev = a
            opts.setdefault(ni, []).append((w * conf, ev))
        for ni, lst in opts.items():
            s = sum(v for v, _e in lst)
            ev = 'llm' if any(e == 'llm' for _v, e in lst) else lst[0][1]
            if (ci, ni) in asr_hit:
                s = min(1.0, s + 0.2 * asr_hit[(ci, ni)])
                ev = 'asr_hit+' + ev
            cand.setdefault(ni, {})[ci] = (s, ev)
    # ASR 旁证冲突修正：若该 chunk ASR 命中了别的歌名 → LLM/先验的选择降置信
    for ci in range(m):
        hits = {ni: v for (c2, ni), v in asr_hit.items() if c2 == ci}
        if not hits:
            continue
        chosen = None
        for ni, d in cand.items():
            if ci in d:
                chosen = ni
                break
        if chosen is not None and chosen not in hits:
            top_hit = max(hits, key=hits.get)
            if hits[top_hit] >= 0.9:  # 强 ASR 证据（歌名几乎完整出现在该块）
                s, ev = cand[chosen][ci]
                cand[chosen][ci] = (s * 0.5, 'asr_conflict_down')
                cand.setdefault(top_hit, {}).setdefault(
                    ci, (0.5 * hits[top_hit] + 0.2, 'asr_evidence_priority'))
    # 单调化：DP 取全局最大分数且歌序不回跳
    items = sorted({(ci, ni) for ni, d in cand.items() for ci in d})
    import functools

    @functools.lru_cache(maxsize=None)
    def _dp(ci, last_ni):
        if ci >= m:
            return 0.0, ()
        best, best_path = -1.0, ()
        skip = _dp(ci + 1, last_ni)
        best, best_path = skip[0], skip[1]
        for ni, d in cand.items():
            if ci in d and ni >= last_ni:
                sub = _dp(ci + 1, ni)
                v = d[ci][0] + sub[0]
                if v > best:
                    best, best_path = v, ((ci, ni, d[ci][0], d[ci][1]),) + sub[1]
        return best, best_path

    _b, path = _dp(0, 0)
    _dp.cache_clear()
    out = {}
    for ci, ni, conf, ev in path:
        out[ci] = (ni, round(min(1.0, max(0.0, conf)), 2), ev)
    return out


# ----------------------------------------------------------------------------
# 7) 时间轴估计（ASR 段边界替代比例定位）
# ----------------------------------------------------------------------------
def estimate_timeline(names, chunks, assignment, dur=0.0):
    """输出 [[start, name], ...]（start 来自 ASR chunk 边界；同块多首按块内比例内插；
    未匹配歌摊在空隙）。"""
    n = len(names)
    dur = dur or (chunks[-1]['end'] if chunks else 0.0)
    if not n:
        return []
    matched = {}
    for ci, (ni, conf, ev) in (assignment or {}).items():
        matched.setdefault(ni, []).append((ci, conf, ev))
    rows = []
    used_ci = set()
    # 同一 chunk 被映射了多首歌 → 在块内按歌单位置比例内插（而不是挤在同一点）
    by_chunk = {}
    for ni, lst in matched.items():
        ci0 = lst[0][0]
        by_chunk.setdefault(ci0, []).append(ni)
    for ci0, nis in by_chunk.items():
        nis.sort()
        ch = chunks[ci0]
        span = max(1.0, min(ch['end'], dur or ch['end']) - ch['start'])
        k = len(nis)
        for j, ni in enumerate(nis):
            lst = matched[ni]
            conf, ev = lst[0][1], lst[0][2]
            if k > 1:
                ev = ev + '+interp%d' % k
                conf = conf * 0.85
            rows.append({'ni': ni, 'start': ch['start'] + span * j / float(k),
                         'conf': conf, 'ev': ev, 'chunk': ci0})
        used_ci.add(ci0)
    rows.sort(key=lambda r: r['ni'])
    # 未匹配的歌摊进未覆盖区间（视频头 / chunk 空隙 / 尾部）
    covered = sorted((chunks[ci]['start'], chunks[ci]['end']) for ci in used_ci)
    un_ni = [ni for ni in range(n) if ni not in matched]
    if un_ni:
        holes, prev = [], 0.0
        for a, b in covered:
            if a - prev > 5.0:
                holes.append((prev, a))
            prev = max(prev, b)
        if dur and dur - prev > 5.0:
            holes.append((prev, dur))
        if not holes:
            holes = [(prev, dur)]
        hole_cap = sum(b - a for a, b in holes) or 1.0
        step = 1.0 / max(1, len(un_ni))
        pos = 0
        for ni in un_ni:
            if pos >= len(holes):
                rows.append({'ni': ni, 'start': dur, 'conf': 0.15, 'ev': 'no_asr_proportional',
                             'chunk': -1})
                continue
            a, b = holes[pos]
            st = a + (b - a) * step * pos
            rows.append({'ni': ni, 'start': round(st, 2), 'conf': 0.2,
                         'ev': 'gap_proportional', 'chunk': -1})
            pos += 1
    rows.sort(key=lambda r: r['start'])
    out, seen_t = [], -1.0
    for r in rows:
        st = max(r['start'], seen_t + 1.0) if seen_t >= 0 else r['start']
        seen_t = st
        out.append([round(st, 2), names[r['ni']]])
    return out


# ----------------------------------------------------------------------------
# 8) 主入口
# ----------------------------------------------------------------------------
def refine(item, asr_lines=None, allow_llm=True, cfg=None, source_names=None):
    """主工作流入口。返回 {'ok','names','timed','assignment','report'}；
    ok=False 时调用方保持旧 ordered 行为。只读、不写歌词缓存。"""
    c = dict(CFG_DEFAULT)
    if isinstance(cfg, dict):
        c.update(cfg)
    item = item if isinstance(item, dict) else {}
    key = str(item.get('key') or item.get('bvid') or '')
    try:
        dur = float(item.get('page_duration') or item.get('duration') or 0.0)
    except Exception:
        dur = 0.0
    t0 = time.time()
    rep = {'version': W93C_VERSION, 'key': key, 'llm_used': False, 'provider': '', 'conf': 0.0}
    src = collect_sources(item, allow_comment_get=bool(c.get('allow_comment_get')))
    playlist = extract_songlist(src['title'], src['desc'], src['comments'], dur)
    names = list(source_names or []) or playlist['names']
    names = [n for n in names if _name_ok(n)]
    if len(names) < int(c['min_names']):
        rep['reason'] = 'no_playlist(%d)' % len(names)
        return {'ok': False, 'names': names, 'timed': [], 'assignment': {}, 'report': rep}
    # 有真实时间轴目录（mm:ss 歌名）→ 无需估计，直接采用（conf 1.0）
    if len(playlist['timed']) >= 3 and not source_names:
        rep['source'] = 'metadata_timed'
        rep['conf'] = 1.0
        return {'ok': True, 'names': names, 'timed': [[t, n] for t, n in playlist['timed']],
                'assignment': {}, 'report': rep}
    if not asr_lines:
        asr_lines = load_cached_asr(item, c.get('asr_cache_dir') or None)
    if len(asr_lines) < int(c['min_asr_lines']):
        rep['reason'] = 'no_asr(%d)' % len(asr_lines)
        return {'ok': False, 'names': names, 'timed': [], 'assignment': {}, 'report': rep}
    chunks = chunk_asr(asr_lines, dur, c)
    if not chunks:
        rep['reason'] = 'no_chunks'
        return {'ok': False, 'names': names, 'timed': [], 'assignment': {}, 'report': rep}
    rep['n_names'], rep['n_chunks'], rep['n_asr_lines'] = len(names), len(chunks), len(asr_lines)
    heur = heuristic_map(names, chunks, dur)
    assign = heur
    if allow_llm and len(names) >= 4:
        lm, info = llm_map(names, chunks, c)
        rep.update({k: v for k, v in (info or {}).items() if k in ('llm_used', 'provider', 'wall_sec', 'error')})
        if lm:
            assign = fuse(names, chunks, lm, heur, dur)
            rep['fused'] = True
    if not assign:
        rep['reason'] = 'no_assignment'
        return {'ok': False, 'names': names, 'timed': [], 'assignment': {}, 'report': rep}
    matched = len(set(ni for ni, _c, _e in assign.values()))
    matched_frac = matched / float(len(names))
    confs = [conf for _ni, conf, _e in assign.values()]
    # 证据占比：映射必须真有「LLM 判断」或「ASR 歌名旁证」背书；
    # 纯位置先验（prior）不算证据——否则闲聊评论也能被比例先验"匹配"出高假命中率
    ev_ok = sum(1 for _ni, _cf, ev in assign.values() if 'llm' in ev or ev.startswith('asr_hit'))
    evidence_frac = ev_ok / float(len(assign)) if assign else 0.0
    rep['matched_frac'] = round(matched_frac, 2)
    rep['conf'] = round(sum(confs) / len(confs), 2) if confs else 0.0
    rep['n_matched'] = matched
    rep['evidence_frac'] = round(evidence_frac, 2)
    span_a = chunks[0]['start']
    span_b = max(ch['end'] for ch in chunks)
    span_frac = (span_b - span_a) / dur if dur > 0 else 1.0
    rep['asr_span_frac'] = round(span_frac, 2)
    if matched_frac < float(c['min_matched_frac']) or rep['conf'] < float(c['min_conf']) \
            or evidence_frac < float(c['min_evidence_frac']) \
            or span_frac < float(c['min_asr_span_frac']):
        rep['reason'] = 'low_confidence'
        return {'ok': False, 'names': names, 'timed': [], 'assignment': assign, 'report': rep}
    timed = estimate_timeline(names, chunks, assign, dur)
    if len(timed) < 2:
        rep['reason'] = 'timeline_too_short'
        return {'ok': False, 'names': names, 'timed': [], 'assignment': assign, 'report': rep}
    rep['wall_sec'] = round(time.time() - t0, 2)
    rep['chunks'] = [{'start': ch['start'], 'end': ch['end'], 'n_lines': ch['n_lines']} for ch in chunks]
    rep['assignment'] = {str(ci): {'song': ni + 1, 'name': names[ni], 'conf': conf, 'ev': ev}
                         for ci, (ni, conf, ev) in sorted(assign.items())}
    return {'ok': True, 'names': names, 'timed': timed, 'assignment': assign, 'report': rep}


def refine_enabled(flag=True):
    return flag is not False  # cfg['ordered_llm_refine'] 显式 False 才关闭
