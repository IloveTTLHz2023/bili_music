# -*- coding: utf-8 -*-
"""W13：多歌手/多歌曲混剪（Mashup / Remix / 梦幻联动 / 串烧片段）歌词识别与原词抽取打轴。

用户目标（原话）：「每一句都要对上；最好都从原歌曲歌词中抽取，字不会错；把这些句子抽出来后给它打轴；
把这种超高难度情况整合进歌词生成能力」。

核心思路（纯标准库 + 可注入依赖，离线可测；不在导入期加载 app/lyrics/网络/GPU）：
1. 标题解析 parse_mashup_title：从标题/简介解析多歌手多歌名（x/×/&/vs/+/／/《》等分隔符），
   去除「【】/Remix/梦幻联动第X弹/建议佩戴耳机食用」等噪声；给出每首来源歌（artist+song+别名+语种）；
   非混剪常规视频（只有 1 首）不触发。
2. 原词获取（生产依赖 build_prod_deps，只读）：复用 lyrics.py 的多源搜索/候选抓取（酷狗/网易云/咪咕/LRCLIB/酷我），
   为每首来源歌抓候选原词（带时间或纯文本皆可）；并尝试抓「混剪合体版（同 Remix）」的带时间参考词（含本地
   lyrics/<key>.presongid.json 缓存候选），用于确定剪辑顺序与粗时间；参考词必须与视频时长吻合且与原词高重合才采用。
   任何网络失败都降级（保留无词来源 + 走 ASR）。
3. 音频分段归属（纯函数，不新跑 ASR/GPU）：读取本机已有逐句/逐字 ASR 缓存（smart_lyric.read_cached_asr /
   linewise_asr.json），用「动态规划序列对齐」把 ASR 句/参考词句对到各来源歌的原词行（支持跨行合并/拆分、顺序跳跃、
   副歌重复、交替、同一首多段），按 中文/假名/拉丁 字符集与模糊相似度（difflib + bigram Dice + 局部覆盖）容忍 ASR 听错。
4. 原词抽取 + 打轴：输出文字一律取原曲歌词原文（一字不改）；把原句用参考词时间/ASR 句时间定粗位，再用本机逐字
   ASR chars 做字符级锚点吸附（中位数偏移 + 收缩系数 + 限幅），保证时间单调、覆盖整视频；无法归属的有人声段回退
   ASR 原句（mode=asr_fallback，宁滥勿缺不空行）；绝不编造原词。
5. 元数据 / 缓存 / 档案 / 接口：结果写 lyrics/<key>.json，带 mashup / mashup_sources / mashup_segments / line_origin /
   mashup_stats；confirmed_by_user / manual_aligned 缓存不被自动覆盖；写 lyric_archive；同视频二次命中 0 计算。
6. 与 long_mix 关系：短/中时长多歌手混剪走 mashup（should_take_precedence），超长（>=360s）/串烧合辑/整专仍走 long_mix。
"""
from __future__ import annotations

import bisect
import difflib
import json
import math
import os
import re
import threading
import time
import unicodedata

__all__ = [
    'MODULE_VERSION', 'DEFAULT_CONFIG', 'norm_text', 'song_aliases',
    'parse_mashup_title', 'is_mashup_candidate', 'should_take_precedence',
    'compose_mashup', 'generate_for_item', 'build_prod_deps',
    'start', 'get_status', 'lyrics_response', 'smart_gen_start', 'smart_status',
    'has_state', 'is_candidate', 'auto_enabled',
    'set_deps_factory', 'reset_for_tests',
]

MODULE_VERSION = 'mashup-1.0'

DEFAULT_CONFIG = {
    # 触发边界
    'min_songs': 2,
    'max_songs': 4,
    'long_mix_min_duration': 360.0,
    # 参考词（混剪合体版）→ 原词行 匹配
    'ref_min_sim': 0.52,
    'ref_min_cover': 0.58,
    'ref_max_cover': 1.65,
    'ref_min_total_ratio': 0.42,
    'span_max': 3,
    # ASR 听写句 → 原词行 匹配（容忍听错/空耳；同时要求足够比例字符真正匹配，避免零星同字误归属）
    'asr_min_sim': 0.36,
    'asr_min_cover': 0.34,
    'asr_max_cover': 3.2,
    'asr_span_max': 2,
    'asr_min_matched': 3,
    'asr_min_match_ratio': 0.42,
    # 逐字 ASR 锚点吸附（保守：只做小幅度精修，避免空耳 ASR 把已准确的时间带偏）
    'anchor_min_chars': 3,
    'anchor_min_ratio': 0.22,
    'anchor_min_shift': 0.16,
    'anchor_max_shift': 0.45,
    'anchor_shrink': 0.5,
    'anchor_row_min_sim': 0.24,
    'asr_line_anchor_sim': 0.55,
    # 分段 / 排序
    'segment_gap_sec': 18.0,
    'min_line_gap': 0.22,
    # 参考词时长容差
    'ref_duration_tol_sec': 12.0,
    'ref_duration_tol_ratio': 0.12,
    # 检索预算（秒）
    'fetch_budget_sec': 30.0,
    'song_fetch_budget_sec': 20.0,   # W38: 14s 太紧易致混剪单曲缺句（审计 P0），放宽到 20s
    # W53：简介/评论区歌名 → LLM 分析 + ASR 多证据（补全来源歌/顺序；默认开启，失败静默回退；BM_LONGMIX_META_SONGID=0 关）
    'meta_songid': {'enabled': True},
}


# ============================================================================
# 一、基础文本工具（纯函数）
# ============================================================================
_SHINJITAI = {
    '戱': '戯', '惱': '悩', '戲': '戯', '樂': '楽', '藥': '薬', '氣': '気', '廣': '広', '鐵': '鉄', '藝': '芸',
    '戰': '戦', '國': '国', '學': '学', '變': '変', '邊': '辺', '點': '点', '聲': '声', '體': '体',
    '臺': '台', '灣': '湾', '畫': '画', '會': '会', '說': '説', '讀': '読', '聽': '聴', '戀': '恋',
    '惡': '悪', '萬': '万', '與': '与', '來': '来', '時': '時', '間': '間', '見': '見', '語': '語',
    '話': '話', '記': '記', '憶': '憶', '場': '場', '無': '無', '線': '線', '車': '車', '馬': '馬',
    '鳥': '鳥', '魚': '魚', '風': '風', '雨': '雨', '雲': '雲', '電': '電', '靈': '霊', '師': '師',
    '禮': '礼', '儀': '儀', '義': '義', '龍': '竜', '寫': '写', '豐': '豊', '劍': '剣', '櫻': '桜',
    '淚': '涙', '顏': '顔', '廣': '広', '轉': '転', '輕': '軽', '顯': '顕', '驗': '験', '權': '権',
    '歡': '歓', '觀': '観', '覽': '覧', '寶': '宝', '實': '実', '寫': '写', '處': '処', '斷': '断',
    '應': '応', '對': '対', '屆': '届', '島': '島', '帶': '帯', '廢': '廃', '張': '張', '彈': '弾',
    '從': '従', '復': '復', '徵': '徴', '德': '徳', '心': '心', '念': '念', '愛': '愛', '態': '態',
    '慣': '慣', '憂': '憂', '懷': '懐', '懸': '懸', '戀': '恋', '才': '才', '據': '拠', '擇': '択',
    '擔': '担', '據': '拠', '數': '数', '斷': '断', '舊': '旧', '曉': '暁', '榮': '栄', '構': '構',
    '樣': '様', '樓': '楼', '標': '標', '樹': '樹', '橋': '橋', '機': '機', '歷': '歴', '歸': '帰',
    '殘': '残', '殺': '殺', '氣': '気', '決': '決', '沒': '没', '溝': '溝', '滅': '滅', '滿': '満',
    '漢': '漢', '濟': '済', '營': '営', '獨': '独', '現': '現', '理': '理', '產': '産', '當': '当',
    '發': '発', '盡': '尽', '盤': '盤', '眾': '衆', '確': '確', '禍': '禍', '種': '種', '稱': '称',
    '穩': '穏', '競': '競', '筆': '筆', '節': '節', '範': '範', '築': '築', '簡': '簡', '終': '終',
    '經': '経', '綠': '緑', '維': '維', '網': '網', '緊': '緊', '總': '総', '聯': '連', '職': '職',
    '腦': '脳', '臨': '臨', '與': '与', '舊': '旧', '舞': '舞', '艷': '艶', '藝': '芸', '處': '処',
    '蟲': '虫', '衝': '衝', '裝': '装', '覺': '覚', '覽': '覧', '觀': '観', '計': '計', '記': '記',
    '試': '試', '詩': '詩', '話': '話', '該': '該', '詳': '詳', '認': '認', '語': '語', '誤': '誤',
    '說': '説', '誰': '誰', '課': '課', '調': '調', '談': '談', '請': '請', '論': '論', '諸': '諸',
    '讀': '読', '變': '変', '讓': '譲', '讚': '賛', '豐': '豊', '貓': '猫', '貝': '貝', '負': '負',
    '財': '財', '貢': '貢', '貧': '貧', '貨': '貨', '貫': '貫', '責': '責', '貴': '貴', '買': '買',
    '貸': '貸', '貿': '貿', '費': '費', '賀': '賀', '賞': '賞', '賢': '賢', '賣': '売', '質': '質',
    '賴': '頼', '賺': '賺', '購': '購', '賽': '賽', '贈': '贈', '贊': '賛', '贏': '贏', '紅': '紅',
    '純': '純', '紙': '紙', '級': '級', '紛': '紛', '素': '素', '紡': '紡', '索': '索', '緊': '緊',
    '細': '細', '紳': '紳', '紹': '紹', '終': '終', '組': '組', '結': '結', '絕': '絶', '絡': '絡',
    '給': '給', '統': '統', '絲': '糸', '絆': '絆', '經': '経', '綜': '綜', '綠': '緑', '維': '維',
    '綱': '綱', '網': '網', '緊': '緊', '緒': '緒', '線': '線', '緝': '緝', '緣': '縁', '編': '編',
    '緩': '緩', '練': '練', '縛': '縛', '縣': '県', '縮': '縮', '縱': '縦', '總': '総', '績': '績',
    '繁': '繁', '織': '織', '繋': '繋', '繪': '絵', '繼': '継', '續': '続', '纏': '纏', '罰': '罰',
    '羅': '羅', '罷': '罷', '義': '義', '習': '習', '翻': '翻', '老': '老', '考': '考', '者': '者',
    '而': '而', '耐': '耐', '耳': '耳', '聊': '聊', '聖': '聖', '聞': '聞', '聚': '聚', '聰': '聡',
    '聲': '声', '職': '職', '聽': '聴', '肅': '粛', '勝': '勝', '腦': '脳', '腳': '脚', '臉': '顔',
    '臘': '臘', '臨': '臨', '興': '興', '舉': '挙', '舊': '旧', '艦': '艦', '節': '節', '範': '範',
    '處': '処', '虛': '虚', '號': '号', '虧': '虧', '蟲': '虫', '雖': '雖', '雙': '双', '雜': '雑',
    '雞': '鶏', '離': '離', '難': '難', '雲': '雲', '電': '電', '霧': '霧', '靈': '霊', '靜': '静',
    '響': '響', '頁': '頁', '頂': '頂', '項': '項', '順': '順', '預': '預', '領': '領', '頭': '頭',
    '題': '題', '額': '額', '顏': '顔', '願': '願', '類': '類', '顧': '顧', '顯': '顕', '風': '風',
    '飛': '飛', '飯': '飯', '飲': '飲', '飾': '飾', '飽': '飽', '餅': '餅', '養': '養', '餐': '餐',
    '餘': '余', '館': '館', '馬': '馬', '驅': '駆', '駐': '駐', '駕': '駕', '驗': '験', '騎': '騎',
    '騙': '騙', '騷': '騒', '驟': '驟', '體': '体', '髮': '髪', '鬆': '緩', '鬥': '闘', '鬧': '鬧',
    '魂': '魂', '魅': '魅', '魔': '魔', '魚': '魚', '鮮': '鮮', '鳥': '鳥', '鳴': '鳴', '鴨': '鴨',
    '鴻': '鴻', '鵝': '鵞', '鷹': '鷹', '鹹': '鹹', '鹽': '塩', '麗': '麗', '麥': '麦', '麵': '麺',
    '黃': '黄', '點': '点', '黨': '党', '齊': '斉', '齒': '歯', '齡': '齢', '龍': '竜', '龜': '亀',
    '慾': '欲', '來': '来', '亂': '乱', '爭': '争', '於': '於', '並': '並', '個': '個', '們': '們',
    '僅': '僅', '價': '価', '儀': '儀', '億': '億', '優': '優', '儲': '儲', '兒': '児', '兩': '両',
    '冊': '冊', '寫': '写', '軍': '軍', '凍': '凍', '凱': '凱', '劃': '画', '劉': '劉', '則': '則',
    '剛': '剛', '創': '創', '劇': '劇', '勁': '勁', '動': '動', '務': '務', '勞': '労', '勢': '勢',
    '勵': '励', '勸': '勧', '匯': '匯', '區': '区', '協': '協', '單': '単', '賣': '売', '衛': '衛',
    '卻': '却', '廠': '廠', '厲': '厲', '壓': '圧', '厭': '厭', '厲': '厲', '參': '参', '叢': '叢',
    '雙': '双', '發': '発', '變': '変', '敘': '叙', '疊': '畳', '只': '只', '叫': '叫', '台': '台',
    '葉': '葉', '嘆': '嘆', '嗎': '嗎', '嚇': '嚇', '噴': '噴', '囑': '嘱', '團': '団', '園': '園',
    '圍': '囲', '圖': '図', '圓': '円', '場': '場', '塊': '塊', '塑': '塑', '塔': '塔', '塗': '塗',
    '境': '境', '增': '増', '墨': '墨', '墮': '堕', '墳': '墳', '壓': '圧', '壘': '塁', '壞': '壊',
    '壟': '壟', '壯': '壮', '壺': '壺', '壽': '寿', '夠': '夠', '夢': '夢', '夾': '夾', '奪': '奪',
    '獎': '奨', '奮': '奮', '婦': '婦', '媽': '媽', '娛': '娯', '婁': '婁', '嫁': '嫁', '嫌': '嫌',
    '嫩': '嫩', '學': '学', '寧': '寧', '寶': '宝', '實': '実', '審': '審', '寫': '写', '寬': '寛',
    '寵': '寵', '對': '対', '導': '導', '將': '将', '專': '専', '尋': '尋', '層': '層', '屬': '属',
    '歲': '歳', '島': '島', '峽': '峡', '嵐': '嵐', '嶺': '嶺', '嶽': '岳', '巔': '顛', '礦': '鉱',
    '噴': '噴', '幫': '帮', '幹': '幹', '幾': '幾', '庫': '庫', '應': '応', '底': '底', '廢': '廃',
    '廳': '庁', '延': '延', '建': '建', '異': '異', '棄': '棄', '弄': '弄', '張': '張', '強': '強',
    '彈': '弾', '彎': '弯', '歸': '帰', '當': '当', '錄': '録', '徑': '径', '從': '従', '復': '復',
    '徵': '徴', '德': '徳', '憶': '憶', '懷': '懐', '態': '態', '慶': '慶', '憂': '憂', '憐': '憐',
    '憑': '憑', '憲': '憲', '應': '応', '懶': '惰', '懷': '懐', '懸': '懸', '戀': '恋', '戲': '戯',
    '戰': '戦', '戶': '戸', '拋': '放', '挾': '挟', '捨': '捨', '掃': '掃', '掛': '掛', '採': '採',
    '探': '探', '接': '接', '揮': '揮', '損': '損', '搖': '揺', '搜': '捜', '搞': '搞', '搶': '奪',
    '撐': '撑', '撥': '撥', '播': '播', '擁': '擁', '擇': '択', '擊': '撃', '擋': '遮', '擔': '担',
    '據': '拠', '擠': '詰', '擬': '擬', '擴': '拡', '擺': '揺', '擾': '擾', '攝': '摂', '攢': '攢',
    '攪': '攪', '攬': '攬', '敗': '敗', '敘': '叙', '敵': '敵', '數': '数', '斂': '斂', '斃': '斃',
    '斕': '斕', '斬': '斬', '斷': '断', '無': '無', '舊': '旧', '時': '時', '晉': '晋', '晝': '昼',
    '暈': '暈', '暉': '暉', '暢': '暢', '暫': '暫', '曖': '曖', '書': '書', '會': '会', '朧': '朧',
    '術': '術', '機': '機', '殺': '殺', '雜': '雑', '權': '権', '條': '条', '來': '来', '楊': '楊',
    '極': '極', '構': '構', '槍': '槍', '樂': '楽', '樓': '楼', '標': '標', '樞': '枢', '樣': '様',
    '樹': '樹', '橋': '橋', '檢': '検', '欄': '欄', '權': '権', '歡': '歓', '歐': '欧', '歲': '歳',
    '殘': '残', '殞': '隕', '殺': '殺', '殼': '殻', '毀': '毀', '畢': '畢', '氣': '気', '氫': '水',
}

_S2T_CACHE = None


def _s2t_map():
    """读项目自带 s2t.json（简→繁，只读、缓存）；缺失时返回空表（纯离线可用）。"""
    global _S2T_CACHE
    if _S2T_CACHE is not None:
        return _S2T_CACHE
    mp = {}
    try:
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), 's2t.json')
        if os.path.isfile(p):
            with open(p, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if isinstance(d, dict):
                for k, v in d.items():
                    if isinstance(k, str) and isinstance(v, str) and len(k) == 1 and len(v) == 1:
                        mp[k] = v
    except Exception:
        mp = {}
    _S2T_CACHE = mp
    return mp


def norm_text(s):
    """匹配用归一化：NFKC → 小写 → 片假名转平假名 → 简繁统一（s2t）→ 日文新字体统一 → 仅留字母数字。

    例：'烦恼游戏' 与 '煩悩遊戯' 归一后均为 '煩悩遊戯'；'GO' 与 'Go' 均为 'go'。
    """
    t = unicodedata.normalize('NFKC', str(s or '')).lower()
    mp = _s2t_map()
    out = []
    for ch in t:
        o = ord(ch)
        if 0x30A1 <= o <= 0x30F6:
            ch = chr(o - 0x60)
        elif ch == 'ー':
            continue
        if mp:
            ch = mp.get(ch, ch)
        ch = _SHINJITAI.get(ch, ch)
        if ch.isalnum():
            out.append(ch)
    return ''.join(out)


def _bigrams(s):
    if len(s) < 2:
        return [s] if s else []
    return [s[i:i + 2] for i in range(len(s) - 1)]


def _dice(a, b):
    ba, bb = _bigrams(a), _bigrams(b)
    if not ba or not bb:
        return 0.0
    ca, cb = {}, {}
    for x in ba:
        ca[x] = ca.get(x, 0) + 1
    for x in bb:
        cb[x] = cb.get(x, 0) + 1
    inter = sum(min(v, cb.get(k, 0)) for k, v in ca.items())
    return 2.0 * inter / float(len(ba) + len(bb))


def _sim(a, b):
    """归一化文本相似度：difflib 比率 + bigram Dice 取优，兼顾整句/半句与错字容忍。"""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    la, lb = len(a), len(b)
    if min(la, lb) / float(max(la, lb)) < 0.20:
        return 0.0
    ratio = difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()
    dice = _dice(a, b)
    return max(ratio, dice, 0.5 * ratio + 0.5 * dice)


def _partial_cover(a, b):
    """a 的字符有多少比例能在 b 中按顺序匹配到（ASR 只听到原句一部分/听错时用）。"""
    if not a or not b:
        return 0.0
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    m = sum(bl.size for bl in sm.get_matching_blocks() if bl.size > 0)
    return m / float(max(1, min(len(a), len(b))))


def _fnum(v, default=0.0):
    try:
        return float(v)
    except Exception:
        return default


def _uniq(seq):
    out, seen = [], set()
    for x in (seq or []):
        k = x.strip() if isinstance(x, str) else x
        if k in seen:
            continue
        seen.add(k)
        out.append(k)
    return out


def _script_counts(s):
    s = str(s or '')
    kana = len(re.findall(r'[\u3040-\u30ff]', s))
    han = len(re.findall(r'[\u4e00-\u9fff]', s))
    lat = len(re.findall(r'[A-Za-z]', s))
    return kana, han, lat


def _text_lang(text):
    kana, han, lat = _script_counts(text)
    if kana >= 2 and kana >= han * 0.15:
        return 'ja'
    if lat >= max(4, (kana + han) * 1.5):
        return 'en'
    if han + kana > 0:
        return 'zh'
    return ''


# ============================================================================
# 二、标题解析：多歌手 / 多歌名（纯函数）
# ============================================================================
_SEP_RE = re.compile(r'\s*(?:×|✕|✖|(?<![A-Za-z])[xX](?![A-Za-z])|&|＆|vs\.?|VS\.?|Vs\.?|\+|＋|/|／|\||｜)\s*')
_BRACKET_RE = re.compile(r'【([^【】]{1,80})】|\[([^\[\]]{1,80})\]|（([^（）]{1,60})）|\(([^()]{1,60})\)|「([^「」]{1,60})」|『([^『』]{1,60})』')
_ANGLE_RE = re.compile(r'《([^《》]{1,40})》')
_NOISE_PHRASE_RE = re.compile(
    r'梦幻联动|神仙联动|史诗联动|梦幻|联动(?:第?[一二三四五六七八九十百\d]+弹?)?|第[一二三四五六七八九十百\d]+弹|'
    r'建议(?:佩戴)?耳机(?:食用)?|请(?:佩戴)?耳机|佩戴耳机|戴上耳机|耳机(?:食用)?|食用|'
    r'前方高能|全程高能|高能(?:预警)?|超燃|炸裂|神级(?:现场|混音)?|洗脑|魔性|灵魂|'
    r'(?<![A-Za-z])Remix(?![A-Za-z])|(?<![A-Za-z])Mashup(?![A-Za-z])|(?<![A-Za-z])Mix(?![A-Za-z])|'
    r'混剪版?|串烧版?|剪辑版?|完整版|高音质|无损|高清|超清|4K|1080P|60FPS|官方版?|歌词版?|字幕版?|纯享版?|纯享|'
    r'动态歌词|中字|双语|(?<![A-Za-z])MV(?![A-Za-z])|(?<![A-Za-z])Official(?![A-Za-z])|'
    r'prod\.?\s*by\s*\S+|feat\.?\s*\S+', re.I)
_GENERIC_TOKENS = {
    'remix', 'mashup', 'mix', 'dj', 'dj版', '版', 'remix版', '混剪', '混剪版', '串烧', '串烧版', '合集', '合辑', '连唱',
    '组曲', '联动', '梦幻联动', '音乐', '歌曲', '歌', '曲', 'music', 'song', 'bgm', 'mv', '完整版', '高音质', '无损',
    '高清', '4k', '纯享', '现场', 'live', '官方', '歌词', '歌词版', '字幕', '动态歌词', '中字', '双语', '视频',
    '建议佩戴耳机食用', '建议佩戴耳机', '佩戴耳机', '耳机', '食用', '梦幻联动第三弹', '第三弹', '第3弹', '弹',
    '本草纲目x烦恼游戏', 'remix（建议佩戴耳机食用）',
    # W90：曲风/编制/语种类泛词（「东方×管乐/军乐」类标题不得拆成多首歌触发假混剪）
    '管乐', '军乐', '交响', '交响乐', '弦乐', '民乐', '管弦', '管弦乐', '器乐', '纯音乐', '演奏', '翻奏', '电音',
    '舞曲', '慢摇', '热歌', '热单', '粤语', '国语', '日语', '英语', '韩语', '钢琴', '古筝', '八音盒', '吉他', '小提琴',
}
_ARTIST_LATIN_RE = re.compile(r'^[A-Za-z][A-Za-z0-9 .\'\-&]{1,24}$')
# W96：「（X版）」括号里的 X 只有不是这些通用版本描述词时，才当作单曲歌名（如「雨爱版」→ 雨爱）
_VERSION_BASE_STOP = {
    '完整', '纯享', '高清', '高燃', '超燃', '燃', '女声', '男声', '女生', '男生', '童声', '戏腔', '翻唱', '现场',
    '伴奏', '纯音乐', '加长', '精华', '官方', '正式', '原唱', '原版', '修复', '重制', '无损', '合集', '串烧',
    '联动', '合作', '舞台', '录音室', '卡点', '变速', '慢速', '加速', '升调', '降调', '升key', '降key', '钢琴',
    '吉他', '哼唱', '混剪', '剪辑', '特效', '中文', '英文', '日语', '粤语', '方言', '摇滚', '电音', '古风', '治愈',
    '热血', '甜妹', '御姐', '合唱', '对唱', '二创', '鬼畜', '恶搞', '配音', '剧情', '结局', '前奏', '副歌', '高潮',
    '片段', '解说', '精选', 'live', 'dj', 'remix', 'mix', 'mashup', 'ai', 'mv', 'bgm', 'demo', 'cover',
}


def _clean_token(tok):
    s = str(tok or '').strip()
    s = _ANGLE_RE.sub(lambda m: m.group(1), s)
    s = re.sub(r'^[《「『【\[（(“"\'·•\-\s]+|[》」』】\]）)”"\'·•\-\s]+$', '', s)
    s = re.sub(r'[（(][^（）()]{0,24}[）)]', lambda m: (' ' if not re.search(r'remix|版|live|现场|feat', m.group(0), re.I) else ''), s)
    s = _NOISE_PHRASE_RE.sub(' ', s)
    s = re.sub(r'\s+', ' ', s).strip(' -–—|｜:：,，、.。~～!！?？·')
    s = re.sub(r'\s*(?:remix|mashup|mix)\s*$', '', s, flags=re.I).strip()
    # 歌手/期号后缀（如「Reol vol3」「第3弹」「Part 2」）不属于歌名本身
    s = re.sub(r'\s*(?:vol\.?\s*\d+|part\.?\s*\d+|pt\.?\s*\d+|第[一二三四五六七八九十百\d]+(?:弹|期|集|部))\s*$', '', s, flags=re.I).strip()
    s = s.strip(' -–—|｜:：,，、.。~～')
    return s[:36].strip()


def _is_generic_token(tok):
    nt = norm_text(tok)
    if not nt or len(nt) < 2:
        return True
    if str(tok or '').strip().lower() in _GENERIC_TOKENS:
        return True
    if norm_text(tok) in {norm_text(x) for x in _GENERIC_TOKENS if x}:
        return True
    if re.fullmatch(r'(?:remix|mashup|mix|dj|live|mv|bgm|music|song|ver|version|official)+', nt):
        return True
    if re.fullmatch(r'(?:第?[一二三四五六七八九十百\d]+(?:弹|期|集|首|部))', str(tok or '').strip()):
        return True
    # W36：活动/企划/歌单类描述词与 AI 声线/UP 主后缀（如「Kirara展翻唱企划」「AI東 雪蓮」）不是歌名，
    # 不能当第二首歌触发多歌混剪（否则普通单曲标题带「/UP主」或「【A×B 企划】」会被误判成混剪，只能拿 ASR 糊弄成“原词”）。
    ts = str(tok or '').strip()
    if re.search(r'企划|企劃|翻唱企划|音乐节|音樂節|演唱会|演唱會|巡演|巡回|巡迴|歌单|歌單|playlist|大赛|大賽|比赛|比賽|展览|展演', ts, re.I):
        return True
    if re.match(r'^(?:AI|ai)[\s\-_·]*[\u4e00-\u9fffA-Za-z]{1,8}$', ts):
        return True
    return False


def _split_group(text):
    """把一段文本按多歌手/多歌名分隔符拆成 tokens（并清理噪声）。"""
    s = str(text or '').strip()
    if not s:
        return []
    # W24：「歌名+DJ」「歌名+Remix」紧贴无空格的 + 是版本/混音标记（区别于带空格的「A + B」混剪分隔符），不按加号拆成两首
    s = re.sub(r'(?<=\S)\+\s*(?=(?:DJ|dj|Remix|remix)\b)', ' ', s)
    # W111-V6：先剥离独立的 Remix/Mashup/Mix 单词，避免被 x 分隔符拆出 Remi/mi 碎片
    s = re.sub(r'(?<![A-Za-z])(?:remix|mashup|mix)(?![A-Za-z])', ' ', s, flags=re.I)
    parts = _SEP_RE.split(s)
    multi_sep = len(parts) >= 2
    out = []
    for p in parts:
        p = _clean_token(p)
        if not p:
            continue
        if _is_generic_token(p):
            # W111-V6：多段分隔标题中的单字歌名（如「踊×唱×第六感」的踊/唱）保留，但通用单字「歌/曲」仍过滤
            if not (multi_sep and len(norm_text(p)) == 1 and p.strip().lower() not in _GENERIC_TOKENS):
                continue
        out.append(p)
    # 去重（按归一化）
    seen, uniq = set(), []
    for p in out:
        k = norm_text(p)
        if k in seen:
            continue
        seen.add(k)
        uniq.append(p)
    return uniq


def _extract_groups(title):
    """从标题抽取多候选组：先括号内、再正文（按连接符分段/分隔符拆）。返回 [(tokens, source_kind), ...]。"""
    t = str(title or '').strip()
    groups = []
    # 1) 括号内：若内部能拆出 >=2 个有效 token，视为一个候选组
    for m in _BRACKET_RE.finditer(t):
        inner = next((g for g in m.groups() if g is not None), '')
        if not inner:
            continue
        toks = _split_group(inner)
        if len(toks) >= 2:
            groups.append({'tokens': toks, 'from': 'bracket', 'raw': m.group(0)})
    # 2) 去掉括号后的正文，按主连接符（- – — | ｜ : ： ~ ～ 空格连字符）切段
    body = _BRACKET_RE.sub(' ', t)
    body = _NOISE_PHRASE_RE.sub(' ', body)
    body = re.sub(r'\s+', ' ', body).strip()
    # 主分隔：两侧有空格的连字符/竖线/冒号/波浪线，或 ≥2 个连续空格，或全角破折号
    parts = re.split(r'\s*[-–—|｜:：~～]+\s*|\s{2,}', body)
    for p in parts:
        p = p.strip()
        if not p:
            continue
        # 先看是否含《》多首
        angles = _ANGLE_RE.findall(p)
        if len(angles) >= 2:
            toks = [_clean_token(x) for x in angles]
            toks = [x for x in toks if x and not _is_generic_token(x)]
            if len(toks) >= 2:
                groups.append({'tokens': toks, 'from': 'body_angle', 'raw': p})
                continue
        if len(angles) == 1:
            # W36：正文里只有一个《歌名》时也单独成组：
            # 若前面括号组是「【原神×间谍】」这类主题/合作方，会因有两个组而被归为歌手组，
            # 歌名只剩《可莉过家家》1 首 → 不再误判为多歌混剪。
            _a1 = _clean_token(angles[0])
            if _a1 and not _is_generic_token(_a1) and len(norm_text(_a1)) >= 2:
                groups.append({'tokens': [_a1], 'from': 'body_angle', 'raw': p})
                continue
        toks = _split_group(p)
        if len(toks) >= 2:
            groups.append({'tokens': toks, 'from': 'body', 'raw': p})
    # 合并相邻的 body 组？不同段分别是歌手组/歌曲组，保留顺序
    return groups


def _looks_like_artists(tokens):
    """判断一组 token 更像歌手名还是歌名：拉丁名/短名偏歌手，《》/长名偏歌名。"""
    score = 0.0
    for tk in tokens:
        s = str(tk or '').strip()
        if not s:
            continue
        if _ARTIST_LATIN_RE.match(s) and len(s) <= 16:
            score += 2.0
        if any(ch.isascii() and ch.isalpha() for ch in s) and len(re.findall(r'[A-Za-z]', s)) >= 2:
            score += 1.0
        if '《' in s or '》' in s:
            score -= 2.0
        if re.search(r'(?:版|曲|歌|谣|舞|游戯|游戏)$', s) and len(s) >= 4:
            score -= 0.5
    return score > 0


def _pair_sources(artists, songs):
    out = []
    artists = list(artists or [])
    songs = list(songs or [])
    for i, sg in enumerate(songs):
        art = ''
        if len(artists) == len(songs):
            art = artists[i]
        elif len(artists) == 1 and len(songs) == 1:
            art = artists[0]
        out.append({
            'id': 'S%d' % (i + 1),
            'artist': art,
            'song': sg,
            'aliases': song_aliases(sg),
            'lang': _lang_of_name(sg),
            'artist_pool': artists,
        })
    return out


def _lang_of_name(name):
    kana, han, lat = _script_counts(name)
    if kana >= 1:
        return 'ja'
    if lat >= 2 and han == 0:
        return 'en'
    if han >= 1:
        return 'zh'
    return ''


def song_aliases(name):
    """歌名别名候选：原名 + 简繁统一 + 日文新字体（如 烦恼游戏 ↔ 煩悩遊戯）。"""
    s = str(name or '').strip()
    if not s:
        return []
    out = [s]
    norm = norm_text(s)
    try:
        mp = _s2t_map()
        trad = ''.join(mp.get(ch, _SHINJITAI.get(ch, ch)) for ch in s)
        out.append(trad)
        # 去 s2t 后再映射日文新字体（惱→悩/戲→戯/樂→楽/藥→薬 等）
        jp = ''.join(_SHINJITAI.get(ch, ch) for ch in trad)
        out.append(jp)
    except Exception:
        pass
    # 可读变体保留（用于检索/展示）；仅按原始字符串精确去重（归一化后它们等价，但检索时需要各写法）
    out2 = []
    for x in out:
        x = str(x or '').strip()
        if x and x not in out2:
            out2.append(x)
    return out2


def parse_mashup_title(title, item=None):
    """解析标题中的多歌手/多歌名（纯函数，不触网、不 IO）。

    返回 dict:
      is_mashup, reason, signals, artists, songs, sources:[{id,artist,song,aliases,lang,artist_pool}], cleaned_title
    兼容：
      - 【周杰伦 x Reol】梦幻联动第三弹-本草纲目x烦恼游戏 Remix（建议佩戴耳机食用）
      - A x B - 歌甲 x 歌乙 / 歌甲 & 歌乙 (歌手A vs 歌手B) / 歌甲 + 歌乙 / 《歌甲》x《歌乙》
      - 仅歌名：本草纲目 x 烦恼游戏 Remix
      - 运行时实际 item 的 title 可能是简称（如「杰伦xReol vol3」，只是歌手/期号），完整标题在
        search_title / main_title：会逐一解析取「歌曲数+歌手数」最完整的一版。
    非混剪（仅 1 首或无法拆出 >=2 首）返回 is_mashup=False。
    """
    item = item if isinstance(item, dict) else {}
    variants = []

    def _add(x):
        x = re.sub(r'\s+', ' ', str(x or '')).strip()
        if x and x not in variants:
            variants.append(x)

    _add(title)
    try:
        _pc = int(item.get('pages_count') or 0)
    except Exception:
        _pc = 0
    _multi_part = _pc > 1 and bool(str(item.get('part') or '').strip())
    _keys = ('part', 'title') if _multi_part else ('search_title', 'main_title', 'part', 'title')
    for k in _keys:
        _add(item.get(k))
    best = None
    for idx, v in enumerate(variants):
        r = _parse_one_title(v)
        sc = _title_parse_score(r)
        if best is None or sc > best[0]:
            best = (sc, r)
        if idx == 0 and sc >= 30:
            # 主标题本身已解析出多歌手+多首歌，无需再看备用标题
            break
    if best is None:
        return _parse_one_title('')
    r = best[1]
    r['raw_title'] = str(title or r.get('raw_title') or '')
    return r


def _title_parse_score(r):
    if not r or not r.get('is_mashup'):
        return 0
    n_song = len(r.get('songs') or [])
    n_art = len(r.get('artists') or [])
    sc = n_song * 10 + n_art * 5 + (2 if n_art else 0)
    if n_song > 4:
        sc -= 3
    return sc


def _parse_one_title(raw):
    raw = str(raw or '').strip()
    res = {'is_mashup': False, 'reason': '', 'signals': [], 'artists': [], 'songs': [], 'sources': [],
           'raw_title': raw, 'cleaned_title': ''}
    if not raw:
        res['reason'] = '空标题'
        return res
    # W96：括号里「X版」是单曲版本标注，「A VS B（X版）」的正文是对阵/主题不是两首歌
    # （如「【周叔回战】克莱恩VS阿蒙（雨爱版）」实际只唱《雨爱》）；不误伤正文带《》多歌的混剪。
    if '《' not in raw and '》' not in raw:
        _body_nb = _BRACKET_RE.sub(' ', raw)
        if re.search(r'\S\s*vs\.?\s*\S', _body_nb, re.I):
            for _bm in _BRACKET_RE.finditer(raw):
                _inner = next((g for g in _bm.groups() if g is not None), '').strip()
                if not _inner or not _inner.endswith('版') or len(_inner) < 3:
                    continue
                _base = _clean_token(_inner[:-1])
                if (len(norm_text(_base)) >= 2 and not _is_generic_token(_base)
                        and _base.lower() not in _VERSION_BASE_STOP):
                    res['songs'] = [_base]
                    res['cleaned_title'] = _base
                    res['signals'].append('bracket_version_song')
                    res['reason'] = '括号「%s」为单曲版本标注（正文 VS 为对阵/主题，非多歌混剪）' % _inner
                    return res
    groups = _extract_groups(raw)
    if not groups:
        res['reason'] = '标题未解析出多歌手/多歌名分隔结构'
        return res
    # 去重组
    uniq_groups = []
    seen = set()
    for g in groups:
        k = tuple(norm_text(x) for x in g['tokens'])
        if k in seen:
            continue
        seen.add(k)
        uniq_groups.append(g)
    artists, songs = [], []
    if len(uniq_groups) == 1:
        toks = list(uniq_groups[0]['tokens'])
        # 只有一组：默认视为歌名组（如「本草纲目 x 烦恼游戏 Remix」）；
        # 但「艺人A x 艺人B vol3」这类（含 vol/期号 或 全拉丁人名）只是歌手/期号，不能当歌名去搜。
        all_latin = all(_ARTIST_LATIN_RE.match(str(t or '').strip()) for t in toks) and bool(toks)
        has_vol = bool(re.search(r'vol\.?\s*\d+|第[一二三四五六七八九十\d]+弹|part\s*\d+|pt\.?\s*\d+', raw, re.I))
        if all_latin or (has_vol and _looks_like_artists(toks)):
            artists = toks
            songs = []
        else:
            songs = toks
    else:
        g0 = uniq_groups[0]
        rest = []
        for g in uniq_groups[1:]:
            rest.extend(g['tokens'])
        # rest 去重
        rest_u, seen_r = [], set()
        for x in rest:
            k = norm_text(x)
            if k in seen_r:
                continue
            seen_r.add(k)
            rest_u.append(x)
        if len(uniq_groups) == 2:
            g1 = uniq_groups[1]
            # 判断哪组是歌手：括号组在正文组之前/之后都看启发式；有拉丁名的一组优先当歌手
            art0 = _looks_like_artists(g0['tokens'])
            art1 = _looks_like_artists(g1['tokens'])
            if g0['from'] == 'bracket' and g1['from'] != 'bracket':
                artists, songs = list(g0['tokens']), list(g1['tokens'])
            elif g1['from'] == 'bracket' and g0['from'] != 'bracket':
                artists, songs = list(g1['tokens']), list(g0['tokens'])
            elif art0 and not art1:
                artists, songs = list(g0['tokens']), list(g1['tokens'])
            elif art1 and not art0:
                artists, songs = list(g1['tokens']), list(g0['tokens'])
            else:
                # 默认第一组歌手、第二组歌名（常见「歌手A x 歌手B - 歌A x 歌B」）
                artists, songs = list(g0['tokens']), list(g1['tokens'])
        else:
            # 3+ 组：第一个括号/正文组做歌手，其余并作歌名
            artists = list(g0['tokens'])
            songs = rest_u
    # 过滤：歌名去重、去泛词
    songs2, seen_s = [], set()
    for s in songs:
        cs = _clean_token(s)
        if not cs or (_is_generic_token(cs) and not (
                len(norm_text(cs)) == 1 and cs.strip().lower() not in _GENERIC_TOKENS)):
            continue
        k = norm_text(cs)
        if k in seen_s:
            continue
        seen_s.add(k)
        songs2.append(cs)
    artists2 = []
    seen_a = set()
    for a in artists:
        ca = _clean_token(a)
        if not ca or _is_generic_token(ca):
            continue
        k = norm_text(ca)
        if k in seen_a:
            continue
        seen_a.add(k)
        artists2.append(ca)
    min_songs = int(DEFAULT_CONFIG['min_songs'])
    res['artists'] = artists2
    res['songs'] = songs2
    res['cleaned_title'] = ' / '.join(artists2) + (' - ' if artists2 else '') + ' x '.join(songs2)
    if len(songs2) < min_songs:
        res['reason'] = '标题只解析出 %d 首具体歌名（非多歌混剪）' % len(songs2)
        return res
    res['signals'].append('title_multi_song_%d' % len(songs2))
    if artists2:
        res['signals'].append('title_multi_artist_%d' % len(artists2))
    res['is_mashup'] = True
    res['sources'] = _pair_sources(artists2, songs2)
    res['reason'] = '标题解析出 %d 位歌手 / %d 首歌的混剪结构' % (len(artists2), len(songs2))
    return res


# ============================================================================
# 三、接入判定 & 与 long_mix 的优先关系（纯函数）
# ============================================================================
_LONG_MIX_TITLE_RE = re.compile(
    r'串烧|连唱|联唱|串曲|狂串|合集|合辑|组曲|多专辑|专辑连播|整张专辑|整专|歌曲集|精选集|メドレー|medley|non[\s\-]?stop|连播',
    re.I)


def _duration_of(item):
    item = item or {}
    for k in ('page_duration', 'duration', 'dur', 'length'):
        v = _fnum(item.get(k), 0.0)
        if v > 0:
            return v
    return 0.0


def _item_key(item):
    it = item if isinstance(item, dict) else {}
    return str(it.get('key') or it.get('bvid') or '').strip()


def is_mashup_candidate(item, config=None):
    """该视频是否应走多歌混剪（Mashup/Remix/联动）歌词流程（纯函数，不触网）。"""
    cfg = dict(DEFAULT_CONFIG)
    if isinstance(config, dict):
        cfg.update(config)
    item = item if isinstance(item, dict) else {}
    title = str(item.get('title') or item.get('search_title') or '')
    dur = _duration_of(item)
    out = {'use': False, 'reason': '', 'signals': [], 'sources': [], 'artists': [], 'songs': [],
           'parsed': None, 'duration': dur}
    explicit = bool(item.get('mashup') or item.get('force_mashup'))
    # 单曲翻唱保护：标题带翻唱/cover 且没有串烧/合集/多首等明确多曲特征时，不按多歌混剪路由，
    # 避免「孤独摇滚×Kirara展翻唱企划」这类单曲翻唱被 × 误判成 mashup。
    if (not explicit) and re.search(r'(翻唱|翻自|歌ってみた|cover)', title, re.I) and not re.search(r'(串烧|连唱|合集|组曲|medley|mashup|混剪|多首|\d+\s*首|整专|歌单|non[\s\-]?stop)', title, re.I):
        out['reason'] = '单曲翻唱保护（标题含翻唱且无多曲特征，不走多歌混剪）'
        return out
    parsed = parse_mashup_title(title, item)
    out['parsed'] = parsed
    if not parsed.get('is_mashup'):
        if explicit:
            out['reason'] = '显式指定为多歌混剪'
            out['use'] = True
            out['signals'].append('explicit')
            out['sources'] = list(item.get('mashup_sources_hint') or [])
            return out
        out['reason'] = parsed.get('reason') or '非多歌混剪标题'
        return out
    if len(parsed['songs']) > int(cfg['max_songs']):
        out['reason'] = '解析歌名过多（%d 首），更像串烧合集，交由长混剪处理' % len(parsed['songs'])
        return out
    if dur and dur >= float(cfg['long_mix_min_duration']):
        out['reason'] = '超长视频（%.0fs >= %.0fs），交由长混剪动态拼接处理' % (dur, float(cfg['long_mix_min_duration']))
        return out
    out['use'] = True
    out['reason'] = parsed.get('reason') or ''
    out['signals'] = list(parsed.get('signals') or [])
    out['sources'] = list(parsed.get('sources') or [])
    out['artists'] = list(parsed.get('artists') or [])
    out['songs'] = list(parsed.get('songs') or [])
    return out


def should_take_precedence(item, config=None, long_mix_candidate=None):
    """与 long_mix 的分工：短/中时长多歌手混剪走 mashup；超长 / 串烧合辑 / 整专走 long_mix。"""
    det = is_mashup_candidate(item, config)
    if not det.get('use'):
        return False
    item = item if isinstance(item, dict) else {}
    cfg = dict(DEFAULT_CONFIG)
    if isinstance(config, dict):
        cfg.update(config)
    dur = _duration_of(item)
    title = str(item.get('title') or item.get('search_title') or '')
    if item.get('long_mix') or item.get('force_long_mix') or item.get('long_mix_timed') or item.get('long_mix_names') or item.get('tracklist'):
        return False
    if dur and dur >= float(cfg['long_mix_min_duration']):
        return False
    # 标题明确是串烧/合集/整专（且不是「联动/混剪/mashup」类）→ 交给 long_mix
    if _LONG_MIX_TITLE_RE.search(title) and not re.search(r'混剪|mashup|联动|remix', title, re.I):
        return False
    if long_mix_candidate is None:
        try:
            import long_mix_lyric as _lm
            long_mix_candidate = bool(_lm.is_long_mix_candidate(item).get('use'))
        except Exception:
            long_mix_candidate = False
    if long_mix_candidate:
        # long_mix 也认为是候选（例如标题含「混剪」）：时长在长混剪阈值以下且能解析出多首具体歌名时仍由 mashup 接管
        if dur and dur < float(cfg['long_mix_min_duration']) and not _LONG_MIX_TITLE_RE.search(title):
            return True
        if re.search(r'联动|mashup', title, re.I) and (not dur or dur < float(cfg['long_mix_min_duration'])):
            return True
        return False
    return True


# ============================================================================
# 四、歌词文本清洗 / 来源行预处理（纯函数）
# ============================================================================
_CREDIT_TEXT_RE = re.compile(
    r'^\s*(?:作词|作曲|编曲|作詞|作曲|編曲|词曲|詞曲|词|曲|制作人?|製作|混音|母带|母帶|录音|錄音|录音师|和声|和聲|和音|监制|監製|'
    r'出品|发行|發行|统筹|企划|企劃|宣推|企划统筹|OP|SP|ISRC|吉他|贝斯|鼓|鼓手|键盘|键盘手|钢琴|弦乐|'
    r'Arranged|Lyrics?|Composed?|Written|Music|Producer|Mixed|Mixing|Master(?:ing)?|Vocals?|Recorded|Studio)\b',
    re.I)
_STOCK_TEXT_RE = re.compile(
    r'本字幕由|AI语音识别|AI技术生成|智能字幕由|字幕志愿者|请不吝点赞|订阅\s*转发|谢谢观看|感谢观看|请订阅|'
    r'点赞.*关注|Thanks?\s*for\s*watching|Thank\s*you|请打开.*字幕|未经允许.*转载|'
    # W90：Whisper 幻听模板（纯器乐/长静音），不得当作人声证据去锚定原词
    r'Transcription\s+by|CastingWords|Amara\.org|We[\'’]?ll\s+be\s+right\s+back|Please\s+subscribe|'
    r'Subtitles?\s+by|Transcribed\s+by|Translated\s+by', re.I)
_NOISE_ONLY_RE = re.compile(r'^[\W_♪♫~～.…。、・\-—]+$')


def _is_credit_text(txt):
    s = str(txt or '').strip()
    if not s:
        return True
    if _NOISE_ONLY_RE.match(s):
        return True
    if _CREDIT_TEXT_RE.match(s):
        return True
    if _STOCK_TEXT_RE.search(s):
        return True
    # 通用「xxx：yyy」式制作信息（仅当冒号前是短标签且命中制作词）
    m = re.match(r'^([^：:\s]{1,12})\s*[:：]', s)
    if m and re.search(r'作词|作曲|编曲|制作|混音|母带|录音|和声|出品|发行|策划|监制|OP|SP|词|曲', m.group(1)):
        return True
    return False


def _is_stock_text(txt):
    return bool(_STOCK_TEXT_RE.search(str(txt or '')))


def _looks_like_header(txt, nt, song_norms, art_norm):
    """曲库歌词首行常见的「歌名 - 歌手 / 歌手 - 歌名」标题行。"""
    s = str(txt or '')
    if not nt:
        return False
    if nt in ('暂无歌词', '纯音乐请欣赏', '该歌曲没有歌词'):
        return True
    max_song = max([len(x) for x in song_norms] or [0])
    hit_song = any(sn and sn in nt for sn in song_norms)
    if not hit_song:
        return False
    has_dash = bool(re.search(r'[-–—]', s))
    if has_dash and len(nt) <= max_song + len(art_norm or '') + 16:
        return True
    if art_norm and nt.startswith(art_norm) and len(nt) <= len(art_norm) + max_song + 12:
        return True
    if re.match(r'^\s*(?:歌曲名|歌手名|歌名|曲名|artist|title)\s*[:：]', s, re.I):
        return True
    return False


def _prep_song(lines, song_obj):
    """把某首来源歌的候选歌词清洗成 {'lines': [[t,text]], 'norms': [...], 't': [...]}（保留顺序与副歌重复行）。"""
    song_norms = [norm_text(x) for x in ([song_obj.get('song')] + list(song_obj.get('aliases') or [])) if norm_text(x)]
    art_norm = norm_text(song_obj.get('artist') or '')
    out_lines, norms, times = [], [], []
    for idx, x in enumerate(lines or []):
        try:
            if isinstance(x, dict):
                t = float(x.get('t') or x.get('time') or 0)
                txt = str(x.get('text') or '').strip()
            else:
                t = float(x[0])
                txt = str(x[1] or '').strip()
        except Exception:
            continue
        if not txt:
            continue
        if _is_credit_text(txt):
            continue
        nt = norm_text(txt)
        if not nt:
            continue
        if idx <= 1 and _looks_like_header(txt, nt, song_norms, art_norm):
            continue
        out_lines.append([round(max(0.0, t), 2), txt])
        norms.append(nt)
        times.append(round(max(0.0, t), 2))
    return {'lines': out_lines, 'norms': norms, 'times': times}


def _clean_ref_lines(lines, det=None):
    """清洗混剪参考词（合体版带时间歌词）：去标题/制作信息行，按时间排序。返回 [[t, text], ...]。"""
    rows = []
    for idx, x in enumerate(lines or []):
        try:
            if isinstance(x, dict):
                t = float(x.get('t') or x.get('time') or 0)
                txt = str(x.get('text') or '').strip()
            else:
                t = float(x[0])
                txt = str(x[1] or '').strip()
        except Exception:
            continue
        if not txt:
            continue
        if _is_credit_text(txt):
            continue
        nt = norm_text(txt)
        if len(nt) < 1:
            continue
        if idx <= 1 and re.search(r'[-–—]', txt) and re.search(r'remix|mix|版|cover|feat|live', txt, re.I):
            continue
        if idx <= 1 and re.search(r'[-–—]\s*\S{1,16}$', txt) and len(nt) <= 28 and not re.search(r'[\u3040-\u30ff]{3,}', txt):
            # 「歌名 - 上传者/歌手」式首行标题
            if det and any(norm_text(s) and norm_text(s) in nt for s in (det.get('songs') or [])):
                continue
        rows.append([round(max(0.0, t), 2), txt])
    rows.sort(key=lambda r: r[0])
    # 同一时间重复行去重
    out = []
    for r in rows:
        if out and abs(r[0] - out[-1][0]) < 0.05 and norm_text(r[1]) == norm_text(out[-1][1]):
            continue
        out.append(r)
    return out


# ============================================================================
# 五、序列对齐 DP：参考词 / ASR 句 → 各来源歌原词行（纯函数）
# ============================================================================
def _gen_candidates(R, songs, cfg, kind):
    max_span = int(cfg['span_max'] if kind == 'ref' else cfg.get('asr_span_max', 2))
    min_sim = float(cfg['ref_min_sim'] if kind == 'ref' else cfg['asr_min_sim'])
    min_cover = float(cfg['ref_min_cover'] if kind == 'ref' else cfg.get('asr_min_cover', 0.34))
    max_cover = float(cfg['ref_max_cover'] if kind == 'ref' else cfg.get('asr_max_cover', 3.2))
    cands_all = []
    for k, rn in enumerate(R):
        arr = []
        # ASR 句太短（如 2~3 字语气词）容易误配到无关原句：不参与原词归属，改走 ASR 兜底
        if rn and (kind != 'asr' or len(rn) >= 4):
            lr_len = float(len(rn))
            for si, sg in enumerate(songs):
                norms = sg.get('norms') or []
                m = len(norms)
                for s in range(m):
                    concat = ''
                    for L in range(1, max_span + 1):
                        j = s + L - 1
                        if j >= m:
                            break
                        concat += norms[j]
                        if not concat:
                            continue
                        lr = len(concat) / lr_len
                        if lr < min_cover or lr > max_cover:
                            continue
                        sim = _sim(rn, concat)
                        if kind == 'asr':
                            # ASR 听写容忍：除相似度外，要求 ASR 句里有足够比例的字符真正对上原句
                            # （避免只共享「の/歌詞」等零星字就被误归到无关原句；宁走 ASR 兜底也不乱配）
                            smk = difflib.SequenceMatcher(None, rn, concat, autojunk=False)
                            matched_ch = sum(bl.size for bl in smk.get_matching_blocks() if bl.size > 0)
                            if len(rn) >= 4 and len(concat) >= 4:
                                pc = matched_ch / float(max(1, min(len(rn), len(concat))))
                                if pc >= 0.55:
                                    sim = max(sim, 0.7 * pc + 0.3 * sim)
                            if sim < min_sim:
                                continue
                            min_m = int(cfg.get('asr_min_matched', 3))
                            min_mr = float(cfg.get('asr_min_match_ratio', 0.42))
                            if matched_ch < min_m or matched_ch / lr_len < min_mr:
                                continue
                        if sim >= min_sim:
                            arr.append({'si': si, 's': s, 'e': j + 1, 'sim': round(sim, 4), 'L': L})
        arr.sort(key=lambda c: (-c['sim'], c['L'], c['s'], c['si']))
        top, seen = [], set()
        for c in arr:
            kk = (c['si'], c['s'], c['e'])
            if kk in seen:
                continue
            seen.add(kk)
            top.append(c)
            if len(top) >= 10:
                break
        cands_all.append(top)
    return cands_all


def _trans_score(pst, c, kind, cfg):
    if pst is None:
        return 0.0
    psi, ps, pe = pst
    si, s, e = c['si'], c['s'], c['e']
    if psi == si:
        if s >= pe:
            return 0.05 - 0.004 * min(8, s - pe)
        if s < ps:
            # 回到更早位置：允许副歌/段落重复，但需更高相似度
            hi = 0.80 if kind == 'ref' else 0.62
            return -0.28 if c['sim'] >= hi else None
        return None  # 与已用原词区间重叠
    return -0.06 if kind == 'ref' else -0.10


def map_sequence(R, songs, cfg, kind='ref'):
    """把一组待归属文本（R 为归一化字符串列表）按顺序对齐到多首来源歌的原词行。

    返回与 R 等长的列表：命中项为 {'si','s','e','sim','L'}（原词行区间 [s, e)），未命中为 None。
    允许：跨行合并（1 句对多行）、拆行（多句对一行，靠重叠/顺序约束）、跳过未唱原词行、切歌、副歌回绕重复。
    """
    n = len(R)
    if not n or not songs:
        return [None] * n
    cands_all = _gen_candidates(R, songs, cfg, kind)
    NEG = -1e9
    prev = {None: (0.0, None, None)}
    hist = []
    for k in range(n):
        cur = {}
        # 本句未归属（跳过）
        bp_st, bp_v = max(prev.items(), key=lambda kv: kv[1][0])
        cur[None] = (bp_v[0], bp_st, None)
        for c in cands_all[k]:
            st = (c['si'], c['s'], c['e'])
            best_sc, best_prev = NEG, None
            for pst, pv in prev.items():
                tr = _trans_score(pst, c, kind, cfg)
                if tr is None:
                    continue
                sc = pv[0] + c['sim'] + tr
                if sc > best_sc:
                    best_sc, best_prev = sc, pst
            if best_prev is None and prev.get(None) is not None:
                sc0 = prev[None][0] + c['sim']
                if sc0 > best_sc:
                    best_sc, best_prev = sc0, None
            if best_prev is not None or best_sc > NEG / 2:
                if st not in cur or best_sc > cur[st][0]:
                    cur[st] = (best_sc, best_prev, c)
        hist.append(cur)
        prev = cur
    end_st, end_v = max(prev.items(), key=lambda kv: kv[1][0])
    out = [None] * n
    st = end_st
    for k in range(n - 1, -1, -1):
        rec = hist[k].get(st)
        if rec is None:
            break
        _sc, pst, ch = rec
        out[k] = ch
        st = pst
    return out


# ============================================================================
# 六、ASR 预处理 / 逐字锚点吸附（纯函数）
# ============================================================================
def _prep_asr_rows(raw_lines):
    """规整 ASR 句为 [[t0, text, t1, norm], ...]，剔除制作信息/片尾客套等幻听，按时间排序。"""
    out = []
    for x in (raw_lines or []):
        if isinstance(x, dict):
            t0, txt = x.get('t', x.get('start', 0)), x.get('text', '')
            te = x.get('end', 0) or 0
        elif isinstance(x, (list, tuple)) and len(x) >= 2:
            t0, txt = x[0], x[1]
            te = x[2] if len(x) >= 3 else 0
        else:
            continue
        try:
            t0 = float(t0 or 0)
            te = float(te or 0)
        except Exception:
            continue
        txt = re.sub(r'\s+', ' ', str(txt or '')).strip()
        if not txt:
            continue
        nt = norm_text(txt)
        if len(nt) < 2:
            continue
        if _is_credit_text(txt) or _is_stock_text(txt):
            continue
        if te <= t0 + 0.05:
            te = t0 + max(1.0, len(nt) * 0.30)
        out.append([round(max(0.0, t0), 2), txt, round(te, 2), nt])
    out.sort(key=lambda r: r[0])
    merged = []
    for r in out:
        if merged and r[0] < merged[-1][0] + 0.12:
            r[0] = round(merged[-1][0] + 0.20, 2)
            if r[2] <= r[0]:
                r[2] = round(r[0] + 1.0, 2)
        if merged and r[3] == merged[-1][3] and r[0] - merged[-1][0] < 1.5:
            continue
        merged.append(r)
    return merged


def _asr_char_stream(chars):
    out = []
    for c in (chars or []):
        if not isinstance(c, (list, tuple)) or len(c) < 2:
            continue
        ch = str(c[0] or '')
        try:
            t0 = float(c[1])
            te = float(c[2]) if len(c) >= 3 else t0
        except Exception:
            continue
        nt = norm_text(ch)
        if len(nt) != 1:
            continue
        out.append((nt, t0, te))
    out.sort(key=lambda r: r[1])
    return out


def _median(vals):
    v = sorted(vals or [])
    if not v:
        return 0.0
    m = len(v)
    if m % 2 == 1:
        return v[m // 2]
    return 0.5 * (v[m // 2 - 1] + v[m // 2])


def refine_times_by_asr(items, asr_rows, chars, cfg=None):
    """用本机 ASR 逐字时间戳（优先）或逐句时间（次选）把原词行吸附到真实人声起点。

    items: compose 中的中间行列表（会被原地修改 t / anchor / anchor_shift）；仅处理 mode='original' 行。
    返回被吸附（发生时间修正）的行数。
    """
    c = dict(DEFAULT_CONFIG)
    if isinstance(cfg, dict):
        c.update(cfg)
    fs = _asr_char_stream(chars)
    ftimes = [r[1] for r in fs]
    wstr = ''.join(r[0] for r in fs)
    max_sh = float(c['anchor_max_shift'])
    changed = 0
    for b in items:
        if b.get('mode') != 'original':
            continue
        ln = norm_text(b.get('text') or '')
        if len(ln) < 2:
            continue
        t0 = float(b.get('t') or 0.0)
        t1 = float(b.get('t_end') or (t0 + 1.5))
        ldur = max(0.8, min(8.0, t1 - t0))
        shift, why = None, ''
        # (a) 逐字锚点：仅采用「与本行相似度足够高」的 ASR 句内的字符，避免相邻空耳句尾巴把起点带偏
        if wstr:
            lo = t0 - max_sh - 0.2
            hi = t0 + ldur + max_sh + 0.3
            i0 = bisect.bisect_left(ftimes, lo)
            i1 = bisect.bisect_right(ftimes, hi)
            if i1 - i0 >= 2:
                row_ivs = []
                for row in (asr_rows or []):
                    if _sim(row[3], ln) >= float(c.get('anchor_row_min_sim', 0.24)):
                        row_ivs.append((float(row[0]) - 0.08, float(row[2]) + 0.08))
                wsub = wstr[i0:i1]
                tw = ftimes[i0:i1]
                sm = difflib.SequenceMatcher(None, ln, wsub, autojunk=False)
                deltas = []
                for blk in sm.get_matching_blocks():
                    for r in range(blk.size):
                        pl = blk.a + r
                        pw = blk.b + r
                        tc = tw[pw]
                        if row_ivs and not any(a <= tc <= b for a, b in row_ivs):
                            continue
                        est = t0 + (pl / float(max(1, len(ln)))) * ldur
                        deltas.append(tc - est)
                min_pairs = max(int(c['anchor_min_chars']), int(math.ceil(len(ln) * float(c['anchor_min_ratio']))))
                if len(deltas) >= min_pairs:
                    shift = _median(deltas)
                    why = 'asr_chars:%d' % len(deltas)
        # (b) 逐句锚点：只认「起始时间就在本行附近」的 ASR 句（避免同曲相邻近似句把时间抢走）
        if shift is None and asr_rows:
            best = None
            for row in asr_rows:
                at, _atxt, ae, an = row
                if abs(at - t0) > max_sh or ae <= t0:
                    continue
                sim = _sim(an, ln)
                if sim >= float(c['asr_line_anchor_sim']) and (best is None or sim > best[0]):
                    best = (sim, at)
            if best is not None:
                shift = best[1] - t0
                why = 'asr_line:%.2f' % best[0]
        if shift is None:
            continue
        b['anchor_shift'] = round(float(shift), 2)
        if abs(shift) < float(c['anchor_min_shift']):
            b['anchor'] = (b.get('anchor') or 'ref') + '+asr_ok'
            continue
        sh = max(-max_sh, min(max_sh, float(shift))) * float(c['anchor_shrink'])
        b['t'] = round(max(0.0, t0 + sh), 2)
        b['anchor'] = why.split(':')[0] if ':' in why else why
        b['asr_refined'] = True
        changed += 1
    return changed


# ============================================================================
# 七、核心合成：来源歌原词 + 参考词/ASR 归属 + 锚点打轴 → 标准结果
# ============================================================================
def _song_display(sg, title):
    """从候选库标题里取实际原曲名（如「Reol - 煩悩遊戯 (烦恼游戏)」→ 煩悩遊戯）。"""
    raw = re.sub(r'[（(][^）)]*[）)]', ' ', str(title or ''))
    for nm in [sg.get('song')] + list(sg.get('aliases') or []):
        if nm and nm in raw:
            return nm
    return sg.get('song') or ''


def compose_mashup(item, asr=None, chosen_sources=None, ref=None, config=None):
    """核心合成入口（纯函数，不触网/不写盘/不跑 ASR/GPU）。

    item: {'key','title','duration'|'page_duration',...}
    asr: {'lines': [[t, text, end?], ...], 'chars': [[ch, t0, t1], ...], 'lang'}（可为 None）
    chosen_sources: [{'artist','song','aliases','lang','cand': {...}|None,'stat': {...}}, ...]
        其中 cand 为已选定的来源歌原词候选 {'title','duration','lines':[[t,text]...],'source','source_name'}
    ref: {'title','lines':[[t,text]...],'source','source_name','duration'} 或 None（混剪合体版参考词）
    config: 覆盖 DEFAULT_CONFIG

    输出 dict：ok, lines:[[t,text]...], line_origin:[...], mashup:True, mashup_sources, mashup_segments,
    mashup_stats, source='mashup', source_name, match, match_note, align_note, ...
    """
    cfg = dict(DEFAULT_CONFIG)
    if isinstance(config, dict):
        cfg.update(config)
    item = item if isinstance(item, dict) else {}
    key = _item_key(item)
    dur = _duration_of(item)
    det = is_mashup_candidate(item, cfg)
    if not det.get('use'):
        return {'ok': False, 'key': key, 'mashup': False, 'skipped': True,
                'error': det.get('reason') or '非多歌混剪视频'}

    # ---- 1) 来源歌（已选原词候选）→ 内部结构 ----
    src_songs = []
    src_meta = []
    for i, ent in enumerate(chosen_sources or []):
        ent = ent if isinstance(ent, dict) else {}
        s_obj = ent if ('song' in ent and 'cand' in ent) else {'artist': ent.get('artist') or '', 'song': ent.get('song') or '',
                                                               'aliases': ent.get('aliases') or [], 'lang': ent.get('lang') or '',
                                                               'cand': ent.get('cand'), 'stat': ent.get('stat') or {}}
        cand = s_obj.get('cand') if isinstance(s_obj.get('cand'), dict) else None
        prep = _prep_song((cand or {}).get('lines') or [], s_obj)
        sg = {
            'id': 'S%d' % (i + 1),
            'si': i,
            'artist': str(s_obj.get('artist') or ''),
            'song': str(s_obj.get('song') or ''),
            'aliases': list(s_obj.get('aliases') or []),
            'orig_song': _song_display(s_obj, (cand or {}).get('title') or s_obj.get('song') or ''),
            'lines': prep['lines'],
            'norms': prep['norms'],
            'times': prep['times'],
            'source': str((cand or {}).get('source') or ''),
            'source_name': str((cand or {}).get('source_name') or ''),
            'match': str((cand or {}).get('title') or ''),
            'duration': _fnum((cand or {}).get('duration'), 0.0),
        }
        sg['lang'] = _text_lang(' '.join(x[1] for x in sg['lines'][:6])) or str(s_obj.get('lang') or '')
        src_songs.append(sg)
        src_meta.append({
            'id': sg['id'], 'artist': sg['artist'], 'song': sg['song'], 'orig_song_name': sg['orig_song'],
            'aliases': sg['aliases'], 'lang': sg['lang'], 'source': sg['source'], 'source_name': sg['source_name'],
            'match': sg['match'], 'duration': round(sg['duration'], 1) if sg['duration'] else 0,
            'lines_count': len(sg['lines']), 'cand_matched_ref': int((s_obj.get('stat') or {}).get('matched') or 0),
            'has_lyrics': bool(sg['lines']), 'orig_times': [[round(float(x[0]), 2), x[1]] for x in sg['lines']] if len(sg['lines']) <= 80 else [],
        })

    # ---- 2) 参考词 / ASR 预处理 ----
    ref_lines = _clean_ref_lines((ref or {}).get('lines') or [], det) if isinstance(ref, dict) else []
    asr = asr if isinstance(asr, dict) else {}
    asr_rows = _prep_asr_rows(asr.get('lines') or [])
    chars = asr.get('chars') or []

    has_src = any(sg['norms'] for sg in src_songs)

    # ---- 3) 参考词 → 原词行 序列对齐 ----
    ref_map = []
    ref_ok = False
    if ref_lines and has_src:
        R = [norm_text(t) for _t, t in ref_lines]
        ref_map = map_sequence(R, src_songs, cfg, kind='ref')
        mapped = sum(1 for m in ref_map if m)
        if mapped >= 4 and mapped >= len(ref_lines) * 0.30:
            ref_ok = True
        else:
            ref_map = []
    # ---- 4) ASR 句 → 原词行 序列对齐 ----
    asr_map = []
    if asr_rows and has_src:
        A = [r[3] for r in asr_rows]
        asr_map = map_sequence(A, src_songs, cfg, kind='asr')

    # ---- 5) 生成中间行（原词行优先，参考词/ASR 定粗位） ----
    build = []
    used_orig = set()

    def _push_span(si, span, t_start, t_end, sim, mode, anchor, ref_t=None, asr_t=None, span_info=None):
        sg = src_songs[si]
        lens = [max(1, len(sg['norms'][j])) for j in span]
        tot = float(sum(lens)) or 1.0
        cur_t = float(t_start)
        dur_span = max(0.2, float(t_end) - float(t_start))
        for idx, j in enumerate(span):
            seg_d = max(0.15, dur_span * lens[idx] / tot)
            build.append({
                'text': sg['lines'][j][1], 't': cur_t, 't_end': cur_t + seg_d,
                'si': si, 'li': j, 'sim': float(sim), 'mode': mode, 'anchor': anchor,
                'ref_t': ref_t, 'asr_t': asr_t, 'span_of': span_info or (span[0], span[-1] + 1),
            })
            used_orig.add((si, j))
            cur_t += seg_d

    if ref_ok:
        for k, m in enumerate(ref_map):
            if not m:
                continue
            # 注意：参考词里同一原句可以重复出现（副歌/段落重复），不按 used_orig 去重；顺序/重复由序列对齐 DP 保证
            rt = float(ref_lines[k][0])
            if k + 1 < len(ref_lines):
                rt_next = float(ref_lines[k + 1][0])
            else:
                rt_next = min(dur, rt + max(2.2, 0.35 * max(1, m['e'] - m['s']) * 6)) if dur else rt + 2.5
            if rt_next <= rt + 0.2:
                rt_next = rt + 0.2 + 0.6 * (m['e'] - m['s'])
            _push_span(m['si'], list(range(m['s'], m['e'])), rt, rt_next, m['sim'], 'original', 'ref',
                       ref_t=rt, span_info=(m['s'], m['e']))

    # ASR 命中的原词行：若未被参考词覆盖（或没有参考词）则补入
    def _covered(at, ae, margin=0.35):
        for b in build:
            if at < b['t_end'] - margin and ae > b['t'] + margin:
                return True
        return False

    for k, m in enumerate(asr_map):
        if not m:
            continue
        row = asr_rows[k]
        at, ae = float(row[0]), float(row[2])
        span = list(range(m['s'], m['e']))
        # 只按时间覆盖判断：参考词没覆盖到的人声段才用 ASR 归属的原句补齐（同一原句重复唱到也可再次出现）
        covered = _covered(at, ae)
        if covered:
            continue
        ae2 = max(at + 0.6, min(ae, at + 1.2 + 0.42 * sum(max(1, len(src_songs[m['si']]['norms'][j])) for j in span)))
        _push_span(m['si'], span, at, ae2, m['sim'], 'original', 'asr_line',
                   asr_t=at, span_info=(m['s'], m['e']))

    # 无法归属的有人声段 → ASR 原句兜底（宁滥勿缺，不空行）
    fb_n = 0
    for k, row in enumerate(asr_rows):
        if asr_map and asr_map[k] is not None:
            continue
        at, atxt, ae, an = row
        if len(an) < 3:
            continue
        if _covered(at, ae):
            continue
        build.append({'text': atxt, 't': at, 't_end': max(at + 0.6, ae), 'si': -1, 'li': -1, 'sim': 0.0,
                      'mode': 'asr_fallback', 'anchor': 'asr', 'ref_t': None, 'asr_t': at, 'span_of': None})
        fb_n += 1

    if not build:
        return {'ok': False, 'key': key, 'mashup': True, 'skipped': False,
                'error': '多歌混剪：未能从原词/ASR 取得任何可用句', 'mashup_stats': {
                    'ref_used': ref_ok, 'ref_lines': len(ref_lines), 'asr_rows': len(asr_rows),
                    'sources': src_meta}}

    build.sort(key=lambda b: (b['t'], 0 if b['mode'] == 'original' else 1, b.get('li', 99)))
    # 相邻同文本去重（极短间隔重复）
    dedup = []
    for b in build:
        if dedup and norm_text(b['text']) == norm_text(dedup[-1]['text']) and (b['t'] - dedup[-1]['t']) < 1.2:
            continue
        dedup.append(b)
    build = dedup
    # 补 provisional t_end（下一行起点，或估计时长）
    for i, b in enumerate(build):
        est = max(1.2, min(9.0, 0.32 * max(1, len(norm_text(b['text'])))))
        if b['t_end'] <= b['t'] + 0.05:
            b['t_end'] = b['t'] + est
        if i + 1 < len(build):
            nxt = build[i + 1]['t']
            if nxt > b['t'] + 0.12:
                b['t_end'] = min(max(b['t_end'], b['t'] + 0.5), max(b['t'] + 0.5, nxt - 0.02))
        else:
            if dur:
                b['t_end'] = min(dur, max(b['t_end'], b['t'] + est))

    # ---- 6) 逐字/逐句 ASR 锚点吸附 ----
    n_anch = refine_times_by_asr(build, asr_rows, chars, cfg) if (asr_rows or chars) else 0
    build.sort(key=lambda b: (b['t'], 0 if b['mode'] == 'original' else 1, b.get('li', 99)))

    # ---- 7) 单调化 + 最小间隔 + 时长边界 ----
    prev_t = -10.0
    items = []
    for b in build:
        t = max(0.0, float(b['t']))
        if dur and dur > 1.0 and t > dur - 0.05:
            t = dur - 0.05
        if prev_t > -5 and t < prev_t + float(cfg['min_line_gap']):
            t = prev_t + float(cfg['min_line_gap'])
        if dur and dur > 1.0 and t > dur - 0.05:
            continue
        b['t'] = round(t, 2)
        prev_t = b['t']
        items.append(b)
    if dur and dur > 1.0 and len(items) >= 2:
        last = items[-1]
        if last['t_end'] > dur:
            last['t_end'] = dur

    # ---- 8) 行 / 来源元数据 / 分段 ----
    lines_out, origin = [], []
    prev_song_id = None
    segs = []
    cur_seg = None
    for i, b in enumerate(items):
        sg = src_songs[b['si']] if 0 <= b['si'] < len(src_songs) else None
        sim = float(b.get('sim') or 0.0)
        if b['mode'] == 'original':
            conf = 0.55 + 0.43 * min(1.0, sim)
            if b.get('asr_refined') or (b.get('anchor') or '').find('asr') >= 0:
                conf += 0.02
            conf = round(max(0.5, min(0.99, conf)), 3)
        else:
            conf = 0.3
        song_id = sg['id'] if sg else ''
        t = round(float(b['t']), 2)
        lines_out.append([t, str(b['text'])])
        org = {
            't': t,
            'text': str(b['text']),
            'mode': b['mode'],
            'confidence': conf,
            'song_id': song_id,
            'source_song': (sg['orig_song'] if sg else ''),
            'source_artist': (sg['artist'] if sg else ''),
            'source': (sg['source'] if sg else 'asr'),
            'source_name': (sg['source_name'] if sg else '本机ASR听写'),
            'orig_line_no': (b['li'] + 1) if b.get('li', -1) >= 0 else None,
            'orig_time': (round(float(sg['lines'][b['li']][0]), 2) if (sg and b.get('li', -1) >= 0) else None),
            'sim': round(sim, 3),
            'anchor': b.get('anchor') or '',
            'anchor_shift': round(float(b.get('anchor_shift') or 0.0), 2),
            'seg': 0,
        }
        if org['mode'] == 'asr_fallback':
            org['source_song'] = org['source_song'] or ''
        # 分段：连续同一来源歌（或连续 asr_fallback）且间隔 <= segment_gap_sec
        gap = (t - prev_song_id['last_t']) if isinstance(prev_song_id, dict) else None
        new_seg = False
        if cur_seg is None:
            new_seg = True
        elif cur_seg['song_id'] != song_id:
            new_seg = True
        elif gap is not None and gap > float(cfg['segment_gap_sec']):
            new_seg = True
        if new_seg:
            cur_seg = {
                'id': 'seg%d' % (len(segs) + 1), 'index': len(segs) + 1,
                'song_id': song_id, 'song': (sg['orig_song'] if sg else '未归属'),
                'artist': (sg['artist'] if sg else ''),
                'lang': (sg['lang'] if sg else _text_lang(b['text'])),
                'mode': b['mode'], 'start': t, 'end': t, 'lines_count': 0,
                'origin_song': (sg['song'] if sg else ''), 'source': (sg['source'] if sg else 'asr'),
                'source_name': (sg['source_name'] if sg else '本机ASR听写'),
            }
            segs.append(cur_seg)
        cur_seg['end'] = t
        cur_seg['lines_count'] += 1
        org['seg'] = len(segs)
        origin.append(org)
        prev_song_id = {'last_t': t}

    # 分段结束时间 = 段内末行 t_end（不超过下一段起点）
    for si, seg in enumerate(segs):
        seg['end'] = round(float(seg['end']), 2)
        if seg['end'] <= seg['start']:
            seg['end'] = round(seg['start'] + 1.0, 2)

    n_orig = sum(1 for o in origin if o['mode'] == 'original')
    n_fb = len(origin) - n_orig
    ref_mapped_lines = sum(1 for m in ref_map if m) if ref_ok else 0
    asr_mapped = sum(1 for m in asr_map if m) if asr_map else 0
    matched_orig = len(used_orig)
    sum_sim = sum(float(b.get('sim') or 0.0) for b in items if b['mode'] == 'original')
    avg_sim = round(sum_sim / max(1, n_orig), 3)
    asr_anchor_n = sum(1 for o in origin if 'asr' in (o.get('anchor') or ''))
    stats = {
        'ref_used': bool(ref_ok),
        'ref_title': str((ref or {}).get('title') or '') if ref_ok else '',
        'ref_source': str((ref or {}).get('source') or '') if ref_ok else '',
        'ref_lines': len(ref_lines),
        'ref_mapped': ref_mapped_lines,
        'asr_rows': len(asr_rows),
        'asr_mapped': asr_mapped,
        'asr_anchors': asr_anchor_n,
        'asr_refined': n_anch,
        'orig_lines': n_orig,
        'asr_fallback_lines': n_fb,
        'orig_used_from_sources': matched_orig,
        'avg_sim': avg_sim,
        'segments': len(segs),
        'sources': src_meta,
        'duration': dur,
        'elapsed_sec': 0.0,
    }
    # ---- 9) 匹配名 / 说明 ----
    disp = []
    for sg in src_songs:
        if sg['lines']:
            disp.append('%s - %s' % (sg['orig_song'], sg['artist']) if sg['artist'] else sg['orig_song'])
        elif sg['song']:
            disp.append(sg['song'] + '（未取到原词）')
    match_name = ' / '.join(disp) if disp else str(item.get('title') or key)
    seg_desc = '；'.join('%s %.1f~%.1fs(%d句)' % (sg.get('song') or 'ASR', sg['start'], sg['end'], sg['lines_count'])
                         for sg in segs)
    note = ('多歌混剪：标题解析 %d 首歌（%s）；原句全部取自各来源歌原词（一字未改），%s；'
            '%d 句原词 + %d 句 ASR 兜底，共 %d 句；ASR 锚点吸附 %d 句。分段：%s'
            % (len(src_songs), ' × '.join(sg['song'] for sg in src_songs if sg['song']),
               ('按混剪合体版参考词「%s」（%s，%d/%d 句与原词对齐）逐句定位，再用本机逐字人声时间锚点吸附' %
                (stats['ref_title'], stats['ref_source'], ref_mapped_lines, len(ref_lines))) if ref_ok else
               ('未取得同版参考词，按本机 ASR 逐句归属原词并用逐字人声时间锚点吸附'),
               n_orig, n_fb, len(lines_out), asr_anchor_n, seg_desc))
    if n_fb:
        note += '；无法归属的有人声段保留 ASR 原句并标 asr_fallback（宁滥勿缺）'
    align_note = ('原词抽取+打轴：参考词 %d 句→原词 %d 句；ASR %d 句→原词 %d 句；逐字锚点修正 %d 句；平均原词相似度 %.2f'
                  % (ref_mapped_lines, matched_orig, asr_mapped, matched_orig, n_anch, avg_sim))
    out = {
        'ok': True, 'key': key, 'mashup': True, 'mashup_done': True, 'mashup_ver': MODULE_VERSION,
        'source': 'mashup', 'source_name': '多歌混剪原词抽取与打轴',
        'match': match_name,
        'lines': lines_out, 'has_time': True, 'time_ok': True,
        'line_origin': origin, 'mashup_sources': src_meta, 'mashup_segments': segs, 'mashup_stats': stats,
        'ref_used': bool(ref_ok), 'ref_match': stats['ref_title'],
        'match_note': note, 'align_note': align_note,
        'first_time': round(float(lines_out[0][0]), 2) if lines_out else 0.0,
        'last_time': round(float(lines_out[-1][0]), 2) if lines_out else 0.0,
        'duration': dur, 'ts': time.time(), 'cached': False,
        'lang_checked': True, 'linewise_aligned': True, 'linewise_pending': False,
    }
    return out


# ============================================================================
# 八、候选打分 / 选定来源歌原词与参考词（纯函数，供抓取层与测试共用）
# ============================================================================
_BAD_WORDS = (
    ('伴奏', 80), ('纯音乐', 80), ('卡拉', 80), ('无人声', 80), ('消音', 60), ('ins', 20),
    ('dj', 26), ('串烧', 30), ('铃声', 30), ('片段', 26), ('试听', 30), ('卡点', 30),
    ('翻唱', 14), ('翻自', 14), ('cover', 14), ('live', 20), ('现场', 20), ('演唱会', 22), ('改编', 18),
    ('古筝', 20), ('八音盒', 20), ('钢琴', 16), ('学生版', 30), ('网友', 22), ('加速', 20), ('变速', 20),
    ('降调', 20), ('升调', 20), ('慢摇', 20), ('鬼畜', 40), ('音mad', 40), ('mad', 24),
    ('女rap', 26), ('女生版', 16), ('女声', 10), ('合唱', 8), ('群星', 6), ('新版', 10), ('重编', 14),
    ('mix版', 12),
)


def cand_meta_score(cand, song_obj):
    """来源歌原词候选的元信息打分（歌名匹配 + 歌手匹配 + 时长/版本惩罚 + 来源优先级 + 行数）。"""
    cand = cand if isinstance(cand, dict) else {}
    title = str(cand.get('title') or '')
    nt = norm_text(title)
    sc = 0.0
    names = [song_obj.get('song')] + list(song_obj.get('aliases') or [])
    hit_name = False
    for nm in names:
        nn = norm_text(nm)
        if nn and nn in nt:
            hit_name = True
            if str(nm) and str(nm) in title:
                sc += 50
                break
            sc += 44
            break
    if not hit_name:
        sc -= 30
    art = str(song_obj.get('artist') or '')
    if art and norm_text(art) and norm_text(art) in nt:
        sc += 18
    tl = title.lower()
    for w, pen in _BAD_WORDS:
        if w in tl:
            sc -= pen
    dur = _fnum(cand.get('duration'), 0.0)
    if dur:
        if dur < 70:
            sc -= 20
        elif dur > 330:
            sc -= 8
    n_lines = len(cand.get('lines') or [])
    sc += min(max(n_lines, 0), 70) * 0.15
    sc += {'kugou': 2.0, 'netease': 2.0, 'migu': 1.6, 'lrclib': 1.0, 'kuwo': 1.0}.get(str(cand.get('source') or ''), 0.0)
    return round(sc, 2)


def ref_meta_score(title, cand_dur, video_dur, det, item=None):
    """混剪合体版参考词候选打分（歌名全中 + 上传者/歌手 + Remix 特征 + 时长接近）。"""
    nt = norm_text(title)
    sc = 0.0
    songs = list((det or {}).get('songs') or [])
    hit = 0
    for s in songs:
        if any(norm_text(a) and norm_text(a) in nt for a in song_aliases(s)):
            hit += 1
    if songs:
        sc += 34.0 * hit / float(len(songs))
    up = str((item or {}).get('upper') or '')
    if up and norm_text(up) and norm_text(up) in nt:
        sc += 16.0
    for a in ((det or {}).get('artists') or []):
        if a and norm_text(a) and norm_text(a) in nt:
            sc += 6.0
    tl = str(title or '').lower()
    if re.search(r'remix|mashup|混|联动|串|mix', tl):
        sc += 8.0
    vd = _fnum(video_dur, 0.0)
    cd = _fnum(cand_dur, 0.0)
    if vd > 0 and cd > 0:
        diff = abs(cd - vd)
        if diff <= 6:
            sc += 34.0
        elif diff <= 12:
            sc += 22.0
        elif diff <= 18:
            sc += 6.0
        elif diff <= 30:
            sc -= 14.0
        else:
            sc -= 44.0
    for w, pen in _BAD_WORDS:
        if w in tl and w not in ('cover',):
            sc -= pen * 0.6
    return round(sc, 2)


def _ref_duration_ok(rc, video_dur, cfg=None):
    c = dict(DEFAULT_CONFIG)
    if isinstance(cfg, dict):
        c.update(cfg)
    vd = _fnum(video_dur, 0.0)
    cd = _fnum((rc or {}).get('duration'), 0.0)
    if vd <= 0 or cd <= 0:
        return True
    return abs(cd - vd) <= max(float(c['ref_duration_tol_sec']), float(c['ref_duration_tol_ratio']) * vd)


def cand_is_cross_song(title, det, self_song):
    """该候选标题是否同时命中多首来源歌（即「混剪合体版」而非单首原曲歌词）→ 不能当某首来源歌的原词。"""
    nt = norm_text(title)
    if not nt:
        return False
    hits = 0
    for s in ((det or {}).get('sources') or []):
        aliases = [s.get('song')] + list(s.get('aliases') or [])
        for a in aliases:
            na = norm_text(a)
            if na and na in nt:
                hits += 1
                break
    return hits >= 2


def select_candidate_for_song(song_obj, cands, ref_lines, cfg=None):
    """为一首来源歌在多个原词候选里择优：优先「能解释最多参考词行」的版本；无参考词时按元信息分。"""
    c = dict(DEFAULT_CONFIG)
    if isinstance(cfg, dict):
        c.update(cfg)
    cands = [x for x in (cands or []) if isinstance(x, dict) and x.get('lines')]
    if not cands:
        return None, {'matched': 0, 'sum_sim': 0.0, 'meta_score': 0.0}
    if ref_lines:
        R = [norm_text(t) for _t, t in ref_lines]
        best = None
        for cand in cands:
            prep = _prep_song(cand.get('lines') or [], song_obj)
            if len(prep['norms']) < 2:
                continue
            sg = {'id': 'S1', 'si': 0, 'artist': song_obj.get('artist') or '', 'song': song_obj.get('song') or '',
                  'aliases': song_obj.get('aliases') or [], 'orig_song': song_obj.get('song') or '',
                  'lines': prep['lines'], 'norms': prep['norms'], 'times': prep['times']}
            mapped = map_sequence(R, [sg], c, kind='ref')
            matched = sum(1 for m in mapped if m)
            ssum = sum(m['sim'] for m in mapped if m)
            meta = cand_meta_score(cand, song_obj)
            q = matched + 0.5 * ssum + 0.001 * meta + 0.01 * min(len(prep['norms']), 80)
            if best is None or q > best[0]:
                best = (q, cand, {'matched': matched, 'sum_sim': round(ssum, 3), 'meta_score': round(meta, 2)})
        if best is not None and best[2]['matched'] >= 2:
            return best[1], best[2]
    # 无参考词 / 参考词对齐不足：按元信息择优
    cands2 = sorted(cands, key=lambda x: -cand_meta_score(x, song_obj))
    top = cands2[0]
    return top, {'matched': 0, 'sum_sim': 0.0, 'meta_score': cand_meta_score(top, song_obj)}


def select_ref_and_sources(det, source_cands, ref_cands, video_dur, item=None, cfg=None):
    """联合选择：参考词候选 × 每首歌的原词候选。

    source_cands: 与 det['sources'] 等长的列表，每项是该首歌的原词候选列表。
    ref_cands: 混剪合体版参考词候选列表。
    返回 {'ref': chosen_ref_or_None, 'sources': [{'artist','song','aliases','lang','cand','stat'}...], 'ref_tried': n}
    """
    c = dict(DEFAULT_CONFIG)
    if isinstance(cfg, dict):
        c.update(cfg)
    sources = list((det or {}).get('sources') or [])
    # 每首歌的候选先剔除「混剪合体版」（标题同时命中多首来源歌）：合体版只能当参考词，不能当某首原曲的原词
    filtered = []
    for i, s_obj in enumerate(sources):
        cands = source_cands[i] if i < len(source_cands) else []
        filtered.append([x for x in (cands or []) if isinstance(x, dict) and not cand_is_cross_song(x.get('title') or '', det, s_obj)])
    refs = [r for r in (ref_cands or []) if isinstance(r, dict) and r.get('lines')]
    refs = [r for r in refs if _ref_duration_ok(r, video_dur, c)]
    refs.sort(key=lambda r: -ref_meta_score(r.get('title') or '', r.get('duration') or 0, video_dur, det, item))
    best = None
    ref_tried = 0
    for rc in refs[:4]:
        ref_tried += 1
        rl = _clean_ref_lines(rc.get('lines') or [], det)
        if len(rl) < 4:
            continue
        picked = []
        tot_mapped, tot_sim, tot, n_songs_hit = 0, 0.0, len(rl), 0
        for i, s_obj in enumerate(sources):
            cands = filtered[i] if i < len(filtered) else []
            cand, st = select_candidate_for_song(s_obj, cands, rl, c)
            picked.append({'artist': s_obj.get('artist') or '', 'song': s_obj.get('song') or '',
                           'aliases': s_obj.get('aliases') or [], 'lang': s_obj.get('lang') or '',
                           'cand': cand, 'stat': st or {}})
            mt = int((st or {}).get('matched') or 0)
            tot_mapped += mt
            tot_sim += float((st or {}).get('sum_sim') or 0.0)
            if mt >= 2:
                n_songs_hit += 1
        ratio = tot_mapped / float(max(1, tot))
        # 参考词必须至少对齐到 2 首不同来源歌（排除单曲原词被误当参考词）且总对齐率高
        if n_songs_hit >= 2 and tot_mapped >= 6 and ratio >= float(c['ref_min_total_ratio']):
            score = ratio * 100.0 + ref_meta_score(rc.get('title') or '', rc.get('duration') or 0, video_dur, det, item) * 0.25 + tot_sim * 0.1
            if best is None or score > best[0]:
                best = (score, {'ref': rc, 'sources': picked, 'ref_cover': round(ratio, 3),
                                'ref_matched': tot_mapped, 'ref_lines': tot, 'ref_songs_hit': n_songs_hit})
    if best is not None:
        out = best[1]
        out['ref_tried'] = ref_tried
        return out
    # 无可用参考词：按元信息为每首歌选原词
    picked = []
    for i, s_obj in enumerate(sources):
        cands = filtered[i] if i < len(filtered) else []
        cand, st = select_candidate_for_song(s_obj, cands, None, c)
        picked.append({'artist': s_obj.get('artist') or '', 'song': s_obj.get('song') or '',
                       'aliases': s_obj.get('aliases') or [], 'lang': s_obj.get('lang') or '',
                       'cand': cand, 'stat': st or {}})
    return {'ref': None, 'sources': picked, 'ref_tried': ref_tried}


# ============================================================================
# 九、生产依赖（懒加载 lyrics/lyric_archive/lyrics缓存；只读网络、不下载音视频、不跑 ASR/GPU）
# ============================================================================
def _prod_cand_title(pid, sn, L):
    try:
        return L._cand_title(sn, pid)
    except Exception:
        return ''


def _prod_cand_dur(pid, sn, L):
    try:
        return L._cand_duration_sec(sn, pid)
    except Exception:
        return 0


def _song_queries(song_obj):
    song = str(song_obj.get('song') or '')
    names = _uniq([a for a in ([song] + list(song_obj.get('aliases') or [])) if a])[:2]
    arts = _uniq([a for a in ([song_obj.get('artist')] + list(song_obj.get('artist_pool') or [])) if a])
    qs = []
    for art in arts[:2]:
        for nm in names:
            qs.append(('%s %s' % (nm, art)).strip())
    for nm in names:
        qs.append(nm)
        qs.append((nm + ' 原唱').strip())
    return _uniq(qs)[:6]


def build_prod_deps(item=None, key=None, *, fetch_budget=None):
    """构造生产依赖字典（全部懒加载 + 异常兜底；离线测试可整体替换）。

    deps 键：
      read_asr(item) -> {'lines','chars','lang'} | None
      fetch_sources(item, det) -> (source_cands, ref_cands, tried)  # 只读多源检索
      read_cache(key) -> dict|None ; write_cache(key, res) ; archive_put(item, res) -> None
      auto_enabled() -> bool
    """
    key = key or _item_key(item)
    cfg = dict(DEFAULT_CONFIG)
    tried = {'providers': [], 'queries': [], 'ms': 0}

    def _auto_enabled():
        try:
            import play_modes as _pm
            return bool(_pm.bg_subtitle_auto_enabled())
        except Exception:
            return False

    def _read_asr(it):
        try:
            import smart_lyric as _sm
            d = _sm.read_cached_asr(it, max_sec=0)
            if isinstance(d, dict) and (d.get('lines') or d.get('chars')):
                return {'lines': d.get('lines') or [], 'chars': d.get('chars') or [],
                        'lang': d.get('lang') or d.get('asr_lang') or ''}
        except Exception:
            pass
        return None

    def _read_cache(k):
        try:
            import lyrics as _lyr
            d = _lyr._read_cache(str(k or ''))
            return d if isinstance(d, dict) else None
        except Exception:
            return None

    def _write_cache(k, res):
        try:
            import lyric_task_manager as _tm_mw
            if _tm_mw.is_current_thread_cancelled(k):
                return False
        except Exception:
            pass
        try:
            import lyrics as _lyr
            r = dict(res)
            r['key'] = k
            r['lyric_ver'] = getattr(_lyr, 'LYRIC_CACHE_VER', r.get('lyric_ver'))
            r.pop('phon_ver', None)
            try:
                _lyr._attach_phonetics(r)
            except Exception:
                pass
            _lyr._write_cache(k, dict(r, cached=False))
            return True
        except Exception:
            return False

    def _archive_put(it, res):
        try:
            import lyric_archive as _la
            rr = dict(res)
            rr['ok'] = True
            rr['source'] = 'mashup'
            rr['lines_count'] = len(rr.get('lines') or [])
            if rr.get('ts') is not None:
                rr['cache_ts'] = float(rr.get('ts') or 0)
            rr['mashup_note'] = '多歌混剪原词抽取+逐字人声锚点打轴（%d 句）' % len(rr.get('lines') or [])
            fn = getattr(_la, 'record_result', None)
            if callable(fn):
                fn(_item_key(it) or key, getattr(_la, 'OP_LYRIC_GEN', 'lyric_generate'), rr,
                   item=it, source='auto', manual=False, note='多歌混剪原词抽取+打轴完成（mashup）')
        except Exception:
            pass

    def _search_song(song_obj, deadline):
        import lyrics as L
        out = []
        qs = _song_queries(song_obj)
        tried['queries'].extend(qs[:4])
        # 主源：酷狗 + 网易云 + 酷我（命中率高、带时间）；不足再补 咪咕/LRCLIB
        primary = ('kugou', 'netease', 'kuwo')
        fallback = ('migu', 'lrclib')
        fetched_titles = set()

        def _run(pid, qlist=None, dl=None):
            nonlocal out
            dl = deadline if dl is None else dl
            ql = list(qlist or qs)
            if time.time() > dl + 2.0:
                return 0
            t0 = time.time()
            try:
                pool = L._cand_search_pool(pid, ql) or []
            except Exception:
                pool = []
            tried['providers'].append({'pid': pid, 'kind': 'song', 'pool': len(pool), 'ms': int((time.time() - t0) * 1000)})
            if not pool:
                return 0
            scored = []
            for sn in pool:
                ttl = _prod_cand_title(pid, sn, L)
                dur = _prod_cand_dur(pid, sn, L)
                meta = cand_meta_score({'title': ttl, 'duration': dur, 'lines': [None] * 24, 'source': pid}, song_obj)
                scored.append((meta, sn, ttl, dur))
            scored.sort(key=lambda x: -x[0])
            got = 0
            for meta, sn, ttl, dur in scored[:8]:
                if got >= 4 or meta < 16:
                    break
                if time.time() > dl + 2.0:
                    break
                sig = norm_text(ttl)
                if sig in fetched_titles:
                    continue
                try:
                    lines = L._cand_fetch(pid, sn)
                except Exception:
                    lines = None
                if not lines or len(lines) < 6:
                    continue
                fetched_titles.add(sig)
                got += 1
                out.append({'title': ttl, 'duration': dur, 'lines': lines, 'source': pid,
                            'source_name': (L.PROVIDER_MAP.get(pid) or ('', pid))[0],
                            'meta_score': cand_meta_score({'title': ttl, 'duration': dur, 'lines': lines, 'source': pid}, song_obj)})
            return got

        total = 0
        prim_n = len(primary)
        # W38: 原实现共享 deadline，kugou 一慢就对 netease/kuwo 直接 break（审计 P0：豪赌单一源）。
        # 改为按源公平切片：每个剩余主源至少分到 4s 尝试窗口，最晚只到 deadline+8s，绝不因前一个源慢而整源跳过。
        for idx, pid in enumerate(primary):
            now_i = time.time()
            if now_i > deadline + 8.0:
                break
            rem = max(1, prim_n - idx)
            left = deadline + 8.0 - now_i
            dl_i = min(deadline + 8.0, now_i + max(4.0, left / rem))
            got_i = _run(pid, dl=dl_i)
            total += got_i
            tried['providers'].append({'pid': pid, 'kind': 'song_slot', 'got': int(got_i), 'ms': int((time.time() - now_i) * 1000)})
        # 曲库翻页/接口抖动：若拿到的最好候选仍带 Live/翻唱/改编等降权（meta 偏低），换一组查询再补抓一次正版原曲
        best_meta = max([float(c.get('meta_score') or 0) for c in out] or [0.0])
        if best_meta < 58.0 and time.time() < deadline + 6.0:
            song = str(song_obj.get('song') or '')
            arts = _uniq([a for a in ([song_obj.get('artist')] + list(song_obj.get('artist_pool') or [])) if a])
            retry_q = _uniq([('%s %s 原版' % (song, arts[0])).strip() if arts else '', ('%s %s 专辑' % (song, arts[0])).strip() if arts else '', song, qs[0] if qs else ''])
            retry_q = [q for q in retry_q if q][:4]
            if retry_q:
                tried['queries'].extend(retry_q[:2])
                total += _run('kugou', retry_q)
        if total < 2:
            for pid in fallback:
                if time.time() > deadline:
                    break
                total += _run(pid)
        out.sort(key=lambda c: -float(c.get('meta_score') or 0))
        return out

    def _ref_queries(it, det):
        songs = [s.get('song') or '' for s in (det.get('sources') or []) if s.get('song')]
        arts = [a for a in (det.get('artists') or []) if a]
        qs = []
        if len(songs) >= 2:
            qs.append('%sx%s' % (songs[0], songs[1]))
            qs.append('%s %s Remix' % (songs[0], songs[1]))
            if arts:
                qs.append(('%s %s %s' % (' '.join(songs[:2]), ' '.join(arts[:3]), 'Remix')).strip())
        raw = str(it.get('title') or it.get('search_title') or '')
        raw_c = re.sub(r'[【\[（(][^】\]）)]*[】\]）)]', ' ', raw)
        raw_c = _NOISE_PHRASE_RE.sub(' ', raw_c)
        raw_c = re.sub(r'\s+', ' ', raw_c).strip(' -–—|｜:：')
        if raw_c:
            qs.append(raw_c[:30])
        return _uniq([q for q in qs if q])[:4]

    def _search_ref(it, det):
        import lyrics as L
        out = []
        vd = _duration_of(it)
        # 1) 本地 presongid 候选缓存（同视频之前匹配留下的带时间候选，零网络）
        try:
            base = getattr(L, 'LYRIC_DIR', None)
            if not base:
                import paths as _p_ly
                base = _p_ly.dir('lyrics')
        except Exception:
            base = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lyrics')
            pk = _item_key(it) or key
            p = os.path.join(base, pk + '.presongid.json')
            if pk and os.path.isfile(p):
                with open(p, 'r', encoding='utf-8') as f:
                    d = json.load(f)
                dd = d.get('data') if isinstance(d, dict) else None
                if isinstance(dd, dict) and isinstance(dd.get('lines'), list) and len(dd['lines']) >= 6:
                    cdur = _fnum(dd.get('duration'), 0.0) or (_fnum(dd.get('last_time'), 0.0) + 2.0)
                    out.append({'title': str(dd.get('match') or ''), 'lines': dd['lines'], 'duration': cdur,
                                'source': str(dd.get('source') or 'cache'), 'source_name': str(dd.get('source_name') or '本地候选缓存'),
                                '_local': True})
        except Exception:
            pass
        # 2) 只读多源检索合体版/同 Remix 带时间歌词
        qs = _ref_queries(it, det)
        tried['queries'].extend(qs[:3])
        deadline = time.time() + 20.0   # W38: 原 14s 预算过紧（审计 P0）
        # W38: 同 _search_song，按源公平切片，避免前面的源慢导致后面的源被整源跳过
        ref_pids = ('kugou', 'kuwo', 'netease')
        for idx_r, pid in enumerate(ref_pids):
            now_r = time.time()
            if now_r > deadline + 6.0:
                break
            rem_r = max(1, len(ref_pids) - idx_r)
            left_r = deadline + 6.0 - now_r
            dl_r = min(deadline + 6.0, now_r + max(3.0, left_r / rem_r))
            t0 = time.time()
            try:
                pool = L._cand_search_pool(pid, qs) or []
            except Exception:
                pool = []
            tried['providers'].append({'pid': pid, 'kind': 'ref', 'pool': len(pool), 'ms': int((time.time() - t0) * 1000)})
            if not pool:
                continue
            scored = []
            for sn in pool:
                ttl = _prod_cand_title(pid, sn, L)
                dur = _prod_cand_dur(pid, sn, L)
                scored.append((ref_meta_score(ttl, dur, vd, det, it), sn, ttl, dur))
            scored.sort(key=lambda x: -x[0])
            got = 0
            for sc, sn, ttl, dur in scored[:5]:
                if got >= 2 or sc < 12:
                    break
                if time.time() > dl_r + 2.0:
                    break
                try:
                    lines = L._cand_fetch(pid, sn)
                except Exception:
                    lines = None
                if not lines or len(lines) < 6:
                    continue
                got += 1
                out.append({'title': ttl, 'duration': dur, 'lines': lines, 'source': pid,
                            'source_name': (L.PROVIDER_MAP.get(pid) or ('', pid))[0]})
        out.sort(key=lambda r: -ref_meta_score(r.get('title') or '', r.get('duration') or 0, vd, det, it))
        return out

    def _want_ref0_fallback(it, det, dl_all):
        return time.time() < dl_all + 4.0

    def _fetch_sources(it, det):
        t0 = time.time()
        budget = float(fetch_budget or cfg['fetch_budget_sec'])
        deadline_all = t0 + budget
        # 并行抓每首歌（控制在 2~4 首）
        srcs = list(det.get('sources') or [])[:int(cfg['max_songs'])]
        results = [None] * len(srcs)
        refs = []
        # W111：合体版参考词检索 _search_ref 只依赖 (it, det)，与来源歌 _search_song 完全独立——同池并发重叠，消除原串行 10~26s 尾等
        ref_fut = None
        _want_ref0 = _want_ref0_fallback(it, det, deadline_all)
        try:
            from concurrent.futures import ThreadPoolExecutor
            _nw_src = len(srcs)
            _want_ref0 = time.time() < deadline_all + 4.0
            with ThreadPoolExecutor(max_workers=max(2, min(5, max(1, _nw_src) + (1 if _want_ref0 else 0)))) as ex:
                futs = {}
                for i, s_obj in enumerate(srcs):
                    per_dl = min(deadline_all, time.time() + float(cfg['song_fetch_budget_sec']))
                    futs[ex.submit(_search_song, s_obj, per_dl)] = i
                if _want_ref0:
                    ref_fut = ex.submit(_search_ref, it, det)
                for fut, i in futs.items():
                    try:
                        results[i] = fut.result(timeout=max(3.0, deadline_all - time.time() + 6.0))
                    except Exception:
                        results[i] = []
                if ref_fut is not None:
                    try:
                        refs = ref_fut.result(timeout=max(3.0, deadline_all - time.time() + 8.0))
                    except Exception:
                        refs = []
        except Exception:
            if ref_fut is None and _want_ref0:
                try:
                    refs = _search_ref(it, det)
                except Exception:
                    refs = []
            for i, s_obj in enumerate(srcs):
                if isinstance(results[i], list) and results[i]:
                    continue
                per_dl = min(deadline_all, time.time() + float(cfg['song_fetch_budget_sec']))
                try:
                    results[i] = _search_song(s_obj, per_dl)
                except Exception:
                    results[i] = []
        for i in range(len(results)):
            if not isinstance(results[i], list):
                results[i] = []
        tried['ms'] = int((time.time() - t0) * 1000)
        return results, (refs or []), tried

    def _meta_songid(it, asr_lines=None, opts=None):
        """W53：简介/评论区歌名 → LLM 分析 + ASR 多证据（惰性导入；异常/超时静默返回 None）。"""
        try:
            o = dict(opts or {})
            if not o.get('enabled', True):
                return None
            import long_video_meta_songid as _ms
            return _ms.run_meta_songid(it, asr_lines=asr_lines, deps={'read_asr': _read_asr}, config=o)
        except Exception:
            return None

    return {
        'read_asr': _read_asr, 'fetch_sources': _fetch_sources,
        'read_cache': _read_cache, 'write_cache': _write_cache, 'archive_put': _archive_put,
        'auto_enabled': _auto_enabled, 'meta_songid': _meta_songid,
    }


# ============================================================================
# 十、编排：缓存/保护/落盘/档案 + 线程 runner + 接口适配
# ============================================================================
_STATUS = {}         # key -> dict
_RUNNING = {}        # key -> thread
_LOCK = threading.RLock()
_DEPS_FACTORY = None  # 测试可注入：fn(item, key) -> deps
_DEPS_STATS = {}     # 调试：最近一次生成消耗


def set_deps_factory(fn):
    global _DEPS_FACTORY
    _DEPS_FACTORY = fn


def reset_for_tests():
    with _LOCK:
        _STATUS.clear()
        _RUNNING.clear()
        _DEPS_STATS.clear()
    global _DEPS_FACTORY
    _DEPS_FACTORY = None


def _deps_for(item, key):
    if callable(_DEPS_FACTORY):
        return _DEPS_FACTORY(item, key)
    return build_prod_deps(item, key)


def _lazy_read_cache(key):
    try:
        import lyrics as _lyr
        d = _lyr._read_cache(str(key or ''))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def is_candidate(item, config=None):
    try:
        return bool(is_mashup_candidate(item or {}, config).get('use'))
    except Exception:
        return False


def auto_enabled():
    """字幕自动生成开关（沿用 play_modes.bg_subtitle_auto_enabled）。"""
    try:
        import play_modes as _pm
        return bool(_pm.bg_subtitle_auto_enabled())
    except Exception:
        return False


def _is_mashup_cache(cur):
    return bool(isinstance(cur, dict) and (cur.get('mashup') or str(cur.get('source') or '') == 'mashup'))


def _mashup_cache_done(cur):
    if not _is_mashup_cache(cur):
        return False
    if cur.get('mashup_done') is True:
        return True
    return bool(cur.get('ok') and cur.get('lines') and cur.get('smart_verified') and not cur.get('mashup_updating'))


def _is_protected_cache(cur):
    return bool(isinstance(cur, dict) and cur.get('lines') and (cur.get('confirmed_by_user') or cur.get('manual_aligned')))


def _meta_songid_cfg(cfg):
    base = {'enabled': True}
    cur = (cfg or {}).get('meta_songid') if isinstance(cfg, dict) else None
    if isinstance(cur, dict):
        base.update(cur)
    elif isinstance(cur, bool):
        base['enabled'] = bool(cur)
    return base


def _merge_meta_into_det(det, meta_res, cfg):
    """W53：把「简介/评论区歌名 + LLM + ASR」结果保守合并进来源歌列表。

    - 只追加资料佐证过（supported）、标题解析未覆盖的歌（按证据/LLM 顺序），最多到 max_songs；
    - 已有来源歌顺序不变，绝不删除既有来源歌；失败原样返回 det。
    """
    try:
        det = dict(det or {})
        max_songs = int((cfg or {}).get('max_songs') or 4)
        sources = [dict(s) for s in (det.get('sources') or []) if isinstance(s, dict)]
        have = set()
        for s in sources:
            k = norm_text(s.get('song') or '')
            if k:
                have.add(k)
        added = []
        for ms in (meta_res.get('songs') or []):
            if not isinstance(ms, dict) or not ms.get('supported'):
                continue
            title = str(ms.get('title') or '').strip()
            artist = str(ms.get('artist') or '').strip()
            if not title:
                continue
            song, art = title, artist
            parts = [p.strip() for p in re.split(r'\s+[-–—]\s+', title) if p.strip()]
            if len(parts) >= 2 and not art:
                art, song = parts[0], parts[-1]
            k = norm_text(song)
            if not k or k in have:
                continue
            have.add(k)
            added.append({'artist': art, 'song': song, 'aliases': [song], 'lang': '',
                          'meta_evidence': ms.get('evidence') or 'meta'})
            if len(sources) + len(added) >= max_songs:
                break
        det['meta_songid_merged'] = len(added)
        if added:
            det['sources'] = sources + added
            det['meta_songid_note'] = '简介/评论区歌名+LLM+ASR 补全 %d 首来源歌' % len(added)
        return det
    except Exception:
        return det


def generate_for_item(item, asr=None, deps=None, config=None, force=False, write=True):
    """生成（或复用）某视频的多歌混剪歌词；写缓存 + 写 lyric_archive。

    - 同视频命中已完成 mashup 缓存且非 force：0 计算直接返回（cached=True）；
    - confirmed_by_user / manual_aligned 缓存不被自动覆盖（force=True 也不覆盖，遵循固化权威）；
    - 可在测试中注入 deps 与 asr，全离线。
    """
    t_start = time.time()
    item = dict(item or {})
    key = _item_key(item)
    cfg = dict(DEFAULT_CONFIG)
    if isinstance(config, dict):
        cfg.update(config)
    deps = deps if isinstance(deps, dict) else _deps_for(item, key)
    stats = {'search_calls': 0, 'cached': False, 'forced': bool(force), 'asr_calls': 0, 'write_calls': 0, 'archive_calls': 0}

    # 1) 缓存复用 / 固化保护
    read_cache = deps.get('read_cache') or _lazy_read_cache
    try:
        cur = read_cache(key) if key else None
    except Exception:
        cur = None
    if _is_protected_cache(cur):
        out = dict(cur)
        out['cached'] = True
        out['smart_pending'] = False
        out['mashup_preserved'] = True
        stats['cached'] = True
        _DEPS_STATS[key] = stats
        return out
    if not force and _mashup_cache_done(cur) and cur.get('lines'):
        out = dict(cur)
        out['cached'] = True
        out['smart_pending'] = False
        out['mashup'] = True
        out['mashup_done'] = True
        stats['cached'] = True
        _DEPS_STATS[key] = stats
        return out

    # 2) 标题解析 & 判定
    det = is_mashup_candidate(item, cfg)
    if not det.get('use'):
        _DEPS_STATS[key] = stats
        return {'ok': False, 'key': key, 'mashup': False, 'skipped': True,
                'error': det.get('reason') or '非多歌混剪视频'}

    # 3) ASR（只读本机缓存，不新跑 GPU）
    if asr is None and callable(deps.get('read_asr')):
        try:
            stats['asr_calls'] += 1
            asr = deps['read_asr'](item)
        except Exception:
            asr = None

    # 3.5) W53：简介/评论区歌名 → LLM 分析 + ASR 多证据（补全来源歌/顺序；失败静默跳过，不影响原流程）
    meta_res = None
    try:
        mfn = deps.get('meta_songid')
        if callable(mfn):
            mcfg = _meta_songid_cfg(cfg)
            if mcfg.get('enabled'):
                mcfg.update({'mode': 'mashup', 'force': True, 'dur': round(_duration_of(item), 2)})
                meta_res = mfn(item, (asr.get('lines') if isinstance(asr, dict) else None), mcfg)
    except Exception:
        meta_res = None
    if isinstance(meta_res, dict) and meta_res.get('ok') and meta_res.get('used'):
        det = _merge_meta_into_det(det, meta_res, cfg)

    # 4) 抓来源歌原词 + 参考词
    chosen = {'ref': None, 'sources': []}
    tried = {}
    if callable(deps.get('fetch_sources')):
        try:
            stats['search_calls'] += 1
            source_cands, ref_cands, tried = deps['fetch_sources'](item, det)
            chosen = select_ref_and_sources(det, source_cands or [], ref_cands or [],
                                            _duration_of(item), item=item, cfg=cfg)
        except Exception as e:
            tried = {'error': str(e)[:120]}
    # 允许 deps 直接给已选来源（测试/上层覆盖）
    if deps.get('sources') is not None:
        chosen = {'ref': deps.get('ref'), 'sources': deps.get('sources') or [], 'ref_tried': 0}

    # 5) 合成
    res = compose_mashup(item, asr=asr, chosen_sources=chosen.get('sources') or [],
                         ref=chosen.get('ref'), config=cfg)
    res['key'] = key or res.get('key')
    res['ts'] = time.time()
    res['mashup_tried'] = tried
    # W53：附带元数据歌单分析结果（诊断/前端可见；未运行时不加字段，保持既有行为）
    if isinstance(meta_res, dict) and meta_res.get('ok'):
        _ms_pub = {k: meta_res.get(k) for k in (
            'ok', 'used', 'source', 'fallback', 'timeline_ok', 'timeline_source', 'asr_support_ratio',
            'reject_reason', 'evidence', 'llm', 'note', 'elapsed_sec')}
        _ms_pub['merged_sources'] = int(det.get('meta_songid_merged') or 0)
        res['meta_songlist'] = [dict(x) for x in (meta_res.get('songs') or []) if isinstance(x, dict)]
        res['llm_order'] = list(meta_res.get('names') or [])
        res['meta_songid'] = _ms_pub
        if det.get('meta_songid_note'):
            res['match_note'] = (res.get('match_note') or '') + '；' + str(det['meta_songid_note'])
    res['mashup_compute_ms'] = int((time.time() - t_start) * 1000)
    res['cached'] = False
    try:
        res.setdefault('mashup_stats', {})['elapsed_sec'] = round(time.time() - t_start, 2)
        res['mashup_stats']['ref_tried'] = int(chosen.get('ref_tried') or 0)
        res['mashup_stats']['ref_cover'] = float(chosen.get('ref_cover') or 0.0)
        res['mashup_stats']['compute_cached'] = False
    except Exception:
        pass

    if not res.get('ok') or not res.get('lines'):
        _DEPS_STATS[key] = stats
        return res

    # 6) 补齐缓存/核验字段（兼容 smart_verified / linewise_aligned 逻辑）
    dur = _duration_of(item)
    res.update({
        'ok': True,
        'source': 'mashup',
        'source_name': '多歌混剪原词抽取与打轴',
        'mashup': True, 'mashup_done': True,
        'has_time': True, 'time_ok': True,
        'smart_verified': True, 'verified': True, 'verified_audio': True,
        'linewise_aligned': True, 'linewise_pending': False,
        'lang_checked': True,
        'video_type': 'mashup', 'video_type_label': '多歌手/多歌曲混剪（原词抽取+逐句打轴）',
        'duration': dur or res.get('duration') or 0.0,
    })
    try:
        res['asr_match'] = round(max(0.30, float(res.get('mashup_stats', {}).get('avg_sim') or 0.0)), 3)
    except Exception:
        pass
    res.pop('phon_ver', None)
    if not res.get('phonetics'):
        try:
            if callable(deps.get('attach_phonetics')):
                deps['attach_phonetics'](res)
            else:
                import lyrics as _lyr
                _lyr._ensure_phonetics_synced(res)
        except Exception:
            pass
    if not write:
        _DEPS_STATS[key] = stats
        return res

    # 7) 写缓存前再次保护固化/手动缓存（并发/期间被用户固化时不覆盖）
    write_cache = deps.get('write_cache')
    if callable(write_cache):
        try:
            cur2 = read_cache(key) if key else None
            if _is_protected_cache(cur2) and not cur2.get('mashup_preserved'):
                out2 = dict(cur2)
                out2['cached'] = True
                out2['mashup_preserved'] = True
                out2['smart_pending'] = False
                _DEPS_STATS[key] = stats
                return out2
            stats['write_calls'] += 1
            write_cache(key, dict(res))
        except Exception:
            pass
    if callable(deps.get('archive_put')):
        try:
            stats['archive_calls'] += 1
            deps['archive_put'](item, res)
        except Exception:
            pass
    _DEPS_STATS[key] = stats
    return res


def _now():
    return time.time()


def _snapshot(key, started=None, already_running=None):
    with _LOCK:
        st = dict(_STATUS.get(key) or {})
    res = st.get('result') if isinstance(st.get('result'), dict) else None
    lines = res.get('lines') if isinstance(res, dict) and isinstance(res.get('lines'), list) else []
    err = str(st.get('error') or '')
    cancelled = bool(st.get('cancelled')) or str(st.get('state') or '') == 'cancelled'
    try:
        import lyric_task_manager as _tm_norm
        if _tm_norm.is_internal_cancel_text(err):
            cancelled = True
    except Exception:
        pass
    if cancelled:
        err = ''
    out = {
        'ok': bool(st.get('ok', True)) or cancelled,
        'key': key,
        'started': started,
        'already_running': already_running,
        'running': bool(st.get('running')) and not cancelled,
        'done': bool(st.get('done')),
        'cancelled': cancelled,
        'cancel_reason': str(st.get('cancel_reason') or '') if cancelled else '',
        'updating': bool(st.get('running')) and not cancelled,
        'state': ('cancelled' if cancelled else str(st.get('state') or 'idle')),
        'version': int(st.get('version') or 0),
        'stage': str(st.get('stage') or ('旧任务已让位' if cancelled else '')),
        'pct': st.get('pct') or 0,
        'lines': lines,
        'lines_count': len(lines),
        'preview_lines': [list(x[:2]) for x in lines[:500] if isinstance(x, (list, tuple)) and len(x) >= 2],
        'finished': float(st.get('finished') or 0.0),
        'error': err,
        'result': res if not cancelled else None,
        'mashup': True,
    }
    if started is not None:
        out['started'] = bool(started)
    if already_running is not None:
        out['already_running'] = bool(already_running)
    return out


def get_status(key):
    return _snapshot(str(key or ''))


def _idle_payload(key, error=''):
    return {
        'ok': not bool(error), 'key': key, 'running': False, 'done': False, 'updating': False,
        'state': 'idle', 'version': 0, 'mashup': True, 'lines': [], 'lines_count': 0,
        'error': str(error or ''), 'stage': '', 'pct': 0, 'result': None, 'cached': False,
    }


def _cache_payload(key, cur):
    lines = cur.get('lines') if isinstance(cur.get('lines'), list) else []
    return {
        'ok': True, 'key': key, 'running': False, 'done': True, 'updating': False, 'state': 'done',
        'version': int(cur.get('mashup_version') or cur.get('version') or 1),
        'mashup': True, 'mashup_done': True, 'cached': True, 'from_cache': True,
        'source': 'mashup', 'source_name': str(cur.get('source_name') or '多歌混剪原词抽取与打轴'),
        'match': str(cur.get('match') or ''),
        'lines': [list(x) for x in lines], 'lines_count': len(lines),
        'error': '', 'stage': '已完成（多歌混剪原词抽取+打轴）', 'pct': 100,
        'result': dict(cur), 'smart_pending': False, 'partial': False,
    }


def cancel_tasks(keys=None, exclude_keys=None, reason='cancel'):
    """取消多歌混剪任务：立即标记 cancelled、递增 version 令旧 _job 收尾不再覆盖，并通过任务管理器作废旧线程写盘。"""
    now = _now()
    ex = set(exclude_keys or ())
    kset = set(str(k) for k in (keys or []) if k)
    with _LOCK:
        cand = set(kset)
        if keys is None:
            cand = {k for k, st in _STATUS.items() if isinstance(st, dict) and st.get('running')}
        cand -= ex
        for k in cand:
            st = dict(_STATUS.get(k) or {})
            st.update({'key': k, 'running': False, 'done': True, 'cancelled': True,
                       'state': 'cancelled', 'ok': True, 'finished': now, 'result': None,
                       'stage': '已取消（切歌/让位）', 'error': '', 'cancel_reason': str(reason or 'cancelled')[:80]})
            st['version'] = int(st.get('version') or 0) + 1
            _STATUS[k] = st
    try:
        import lyric_task_manager as _tm_mc
        for k in cand:
            for c in list(_tm_mc._ACTIVE.values()):
                if c.key == k and c.finished_ts == 0.0:
                    c.cancel(reason)
    except Exception:
        pass
    return {'ok': True, 'cancelled_keys': sorted(cand), 'ts': now}


def start(item, force=False, config=None, deps=None, background=True):
    """启动多歌混剪生成任务（默认后台线程；background=False 同步执行）。返回快照。"""
    it = dict(item or {})
    key = _item_key(it)
    if not key:
        return dict(_idle_payload('', '缺少视频 key'), started=False, already_running=False)
    it['key'] = key
    with _LOCK:
        th = _RUNNING.get(key)
        if th is not None and th.is_alive() and not force:
            return _snapshot(key, started=False, already_running=True)
        prev_v = int((_STATUS.get(key) or {}).get('version') or 0)
        my_v = prev_v + 1
        _STATUS[key] = {
            'ok': True, 'key': key, 'running': True, 'done': False, 'state': 'running',
            'version': my_v, 'stage': '多歌混剪：解析来源歌并检索原词…', 'pct': 8,
            'started': _now(), 'error': '', 'result': None,
        }

    ctx = None
    try:
        import lyric_task_manager as _tm_mb
        ctx = _tm_mb.begin(key, kind='mashup', register=True, force_refresh=bool(force))
    except Exception:
        ctx = None

    def _job():
        res = None
        err = ''
        cancelled_job = False
        try:
            with _LOCK:
                if _STATUS.get(key) and _STATUS[key].get('version') == my_v:
                    _STATUS[key].update({'stage': '多歌混剪：抽取原词并用逐字人声锚点打轴…', 'pct': 45})
            deps_local = deps if isinstance(deps, dict) else _deps_for(it, key)
            if ctx is not None:
                with ctx.use():
                    res = generate_for_item(it, deps=deps_local, config=config, force=bool(force), write=True)
            else:
                res = generate_for_item(it, deps=deps_local, config=config, force=bool(force), write=True)
            with _LOCK:
                st_now = _STATUS.get(key) or {}
                if st_now.get('version') != my_v or st_now.get('cancelled'):
                    cancelled_job = True
            if not cancelled_job and isinstance(res, dict) and res.get('ok') and res.get('lines'):
                err = ''
            elif not cancelled_job:
                err = str((res or {}).get('error') or '多歌混剪未取得可用歌词')[:160]
        except Exception as e:
            err = ('多歌混剪生成异常：%s' % str(e)[:140])
        finally:
            if ctx is not None:
                try:
                    import lyric_task_manager as _tm_mf
                    _tm_mf.finish_task(ctx)
                except Exception:
                    pass
        with _LOCK:
            st = _STATUS.get(key) or {'key': key, 'version': my_v}
            # 旧版本/被取消任务不覆盖新任务或取消状态
            if st.get('version') != my_v or st.get('cancelled') or cancelled_job:
                return
            st['running'] = False
            st['done'] = True
            st['finished'] = _now()
            st['result'] = res if isinstance(res, dict) else None
            if err:
                st['ok'] = False
                st['state'] = 'error'
                st['error'] = err
                st['stage'] = '未完成：' + err[:60]
                st['pct'] = 100
            else:
                st['ok'] = True
                st['state'] = 'done'
                st['error'] = ''
                st['stage'] = '已完成（多歌混剪原词抽取+打轴）'
                st['pct'] = 100

    if not background:
        _job()
        return _snapshot(key, started=True, already_running=False)
    try:
        th = threading.Thread(target=_job, daemon=True, name='mashup-lyric-' + key[:14])
        with _LOCK:
            _RUNNING[key] = th
        th.start()
    except Exception as e:
        with _LOCK:
            st = _STATUS.get(key)
            if st is not None:
                st.update({'running': False, 'done': True, 'ok': False, 'state': 'error',
                           'error': '后台线程启动失败：%s' % str(e)[:80]})
        return _snapshot(key, started=False, already_running=False)
    return _snapshot(key, started=True, already_running=False)


def has_state(key):
    k = str(key or '').strip()
    if not k:
        return False
    with _LOCK:
        st = _STATUS.get(k)
    if st and str(st.get('state') or '') != 'idle':
        return True
    return _is_mashup_cache(_lazy_read_cache(k))


def lyrics_response(item, key, force=False, deps=None):
    """供 GET /api/lyrics/<key>（src=auto）返回多歌混剪歌词。

    - 命中已完成 mashup 缓存且非 force：直接返回缓存（0 计算）；
    - confirmed_by_user：返回 None 走现有权威缓存逻辑；
    - 已有非混剪可信缓存（bilibili/netease 等）且非 force：返回 None 不打扰；
    - 否则同步生成（仅只读 HTTP 检索 + 本机已有 ASR，不跑 GPU/ASR），失败返回 None 交回现有流程。
    """
    it = dict(item or {})
    k = str(key or _item_key(it)).strip()
    if not it or not k:
        return None
    it['key'] = k
    cur = _lazy_read_cache(k)
    if isinstance(cur, dict) and cur.get('confirmed_by_user'):
        return None
    if not force and _is_mashup_cache(cur) and _mashup_cache_done(cur) and cur.get('lines'):
        out = dict(cur)
        out.update({
            'ok': True, 'key': k, 'cached': True, 'done': True, 'updating': False, 'partial': False,
            'running': False, 'state': 'done', 'mashup': True, 'mashup_done': True,
            'source': 'mashup', 'source_name': str(cur.get('source_name') or '多歌混剪原词抽取与打轴'),
            'smart_pending': False, 'content_suspect': False, 'timeline_suspect': False,
        })
        return out
    if not force and isinstance(cur, dict) and cur.get('ok') and cur.get('lines'):
        src = str(cur.get('source') or '')
        if src not in ('asr_local', 'asr', 'smart_mix', 'mashup') and not _is_mashup_cache(cur):
            # 已有平台字幕/曲库等其它可信缓存：不自动覆盖（用户选源优先）
            return None
    if not force and not auto_enabled():
        return None
    res = generate_for_item(it, deps=deps, force=bool(force))
    if isinstance(res, dict) and res.get('ok') and res.get('lines'):
        out = dict(res)
        out['cached'] = False
        out['smart_pending'] = False
        out['partial'] = False
        out['updating'] = False
        out['done'] = True
        return out
    return None


def smart_gen_start(item, force=True, deps=None):
    """POST /api/lyric/smart_gen：多歌混剪候选走 mashup 后台任务。"""
    it = dict(item or {})
    k = _item_key(it)
    if not k:
        return {'ok': False, 'key': '', 'started': False, 'already_running': False, 'mashup': True, 'error': '缺少 key 参数'}
    it['key'] = k
    snap = start(it, force=bool(force), deps=deps, background=True)
    if snap.get('started') is False and snap.get('already_running') is False:
        return {'ok': False, 'key': k, 'started': False, 'already_running': False, 'mashup': True,
                'error': str(snap.get('error') or '任务启动失败')}
    return {
        'ok': True, 'key': k, 'started': bool(snap.get('started')),
        'already_running': bool(snap.get('already_running')),
        'mashup': True, 'state': snap.get('state') or 'running',
        'stage': snap.get('stage') or '多歌混剪原词抽取+打轴', 'pct': snap.get('pct') or 0,
        'version': snap.get('version') or 0, 'done': bool(snap.get('done')),
        'updating': bool(snap.get('updating')), 'error': str(snap.get('error') or ''),
    }


def smart_status(key):
    """GET /api/lyric/smart_gen_status：若该 key 属于多歌混剪任务/缓存，返回兼容状态；否则 None。"""
    k = str(key or '').strip()
    if not k:
        return None
    with _LOCK:
        st = dict(_STATUS.get(k) or {})
    if st:
        snap = _snapshot(k)
        lines = snap.get('lines') or []
        res = snap.get('result')
        if not isinstance(res, dict) or not res.get('lines'):
            if lines:
                res = {'ok': True, 'key': k, 'source': 'mashup', 'source_name': '多歌混剪原词抽取与打轴',
                       'lines': lines, 'has_time': True, 'mashup': True, 'mashup_done': bool(snap.get('done'))}
            else:
                res = None
        cancelled = bool(snap.get('cancelled'))
        err = '' if cancelled else str(snap.get('error') or '')
        done = bool(snap.get('done'))
        return {
            'ok': True, 'key': k,
            'running': bool(snap.get('running') and not err and not cancelled),
            'done': bool(done),
            'cancelled': cancelled,
            'error': err,
            'stage': str(snap.get('stage') or ('已完成' if done else '多歌混剪原词抽取+打轴')),
            'pct': 100 if done else (snap.get('pct') or 0),
            'video_type': 'mashup',
            'video_type_label': '多歌手/多歌曲混剪（原词抽取+逐句打轴）',
            'method_note': '按标题解析多首来源歌，抽取各歌原词并用本机逐字人声时间锚点逐句打轴；无法归属的有人声段回退 ASR 原句',
            'lines_count': len(lines),
            'result': (res if (done and not cancelled) else None),
            'mashup': True,
            'version': snap.get('version') or 0,
            'updating': bool(snap.get('running')) and not cancelled,
            'lines': lines if not cancelled else [],
            'preview_lines': snap.get('preview_lines') or [],
            'finished': snap.get('finished') or 0.0,
        }
    cur = _lazy_read_cache(k)
    if _is_mashup_cache(cur) and cur.get('lines'):
        payload = _cache_payload(k, cur)
        return {
            'ok': True, 'key': k, 'running': False, 'done': True, 'error': '',
            'stage': '已完成（多歌混剪原词抽取+打轴）', 'pct': 100,
            'video_type': 'mashup', 'video_type_label': '多歌手/多歌曲混剪（原词抽取+逐句打轴）',
            'method_note': str(cur.get('match_note') or '')[:200],
            'lines_count': len(cur.get('lines') or []),
            'result': payload.get('result'), 'mashup': True,
            'version': payload.get('version') or 1, 'updating': False,
            'lines': payload.get('lines') or [],
        }
    return None


# ============================================================================
# 十一、CLI（手工修复/生成某视频缓存：python mashup_lyric.py BVxxxx [force]）
# ============================================================================
def _cli(argv):
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in os.sys.path:
        os.sys.path.insert(0, here)
    key = (argv[1] if len(argv) > 1 else '').strip()
    force = not (len(argv) > 2 and argv[2] == 'noforce')
    if not key:
        print('usage: python mashup_lyric.py <key> [force|noforce]')
        return 2
    import app as _app
    item = None
    for fn in ('find_item', 'item_from_bvid'):
        try:
            f = getattr(_app, fn, None)
            if callable(f):
                item = f(key)
                if item:
                    break
        except Exception:
            continue
    if not item:
        print('item not found:', key)
        return 1
    t0 = time.time()
    res = generate_for_item(dict(item), force=force)
    print(json.dumps({
        'ok': res.get('ok'), 'key': res.get('key'), 'source': res.get('source'),
        'match': res.get('match'), 'lines': len(res.get('lines') or []),
        'first_time': res.get('first_time'), 'last_time': res.get('last_time'),
        'ref_used': res.get('ref_used'), 'ref_match': res.get('ref_match'),
        'segments': res.get('mashup_segments'), 'stats': res.get('mashup_stats'),
        'error': res.get('error'), 'elapsed': round(time.time() - t0, 2),
    }, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    os.sys.exit(_cli(os.sys.argv) or 0)
