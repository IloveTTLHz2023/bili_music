#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""歌词注音：本地规则 + 本地词典（全部离线，不联网）。

支持：
  - 日语：假名（平假名/片假名）→ 赫本式罗马音（汉字保持原样，假名部分转写）
  - 韩语：谚文 → 国语罗马字（逐字分解初声/中声/终声）
  - 英语：CMU 发音词典（phonetics_cmudict.txt.gz）→ 拉丁罗马音（不用 IPA 符号，便于跟读）
  - 俄语/乌克兰语（西里尔字母）→ 拉丁转写
  - 希腊语 → 拉丁转写
  - 其它拉丁字母语言：词典能覆盖的词按英语音转拉丁罗马音，覆盖太低则不作注音
对外接口：annotate_lines(lines) -> [ [phonetic, lang] | None, ... ]
"""
import os
import re
import gzip
import threading

import paths

BASE = paths.RESOURCE_DIR
DICT_GZ = paths.resource_path('phonetics_cmudict.txt.gz')

_LOCK = threading.RLock()
_DICT = None
_DICT_TRIED = False


# ----------------------------------------------------------------------------
# 英语：CMUdict(ARPAbet) -> 拉丁罗马音（纯拉丁字母，不用 IPA 特殊符号）
# ----------------------------------------------------------------------------
_ARPA_LAT = {
    'AA': 'a', 'AE': 'a', 'AH': 'a', 'AO': 'o', 'AW': 'ao', 'AY': 'ai',
    'B': 'b', 'CH': 'ch', 'D': 'd', 'DH': 'z', 'EH': 'e', 'ER': 'er', 'EY': 'ei',
    'F': 'f', 'G': 'g', 'HH': 'h', 'IH': 'i', 'IY': 'i', 'JH': 'j', 'K': 'k',
    'L': 'l', 'M': 'm', 'N': 'n', 'NG': 'ng', 'OW': 'ou', 'OY': 'oi', 'P': 'p',
    'R': 'r', 'S': 's', 'SH': 'sh', 'T': 't', 'TH': 's', 'UH': 'u', 'UW': 'u',
    'V': 'v', 'W': 'w', 'Y': 'y', 'Z': 'z', 'ZH': 'zh',
}


def _arpa_to_romaji(seq):
    out = []
    for tok in seq.split():
        tok = tok.strip()
        if not tok:
            continue
        base = tok.rstrip('012')
        s = _ARPA_LAT.get(base)
        if s is None:
            continue
        out.append(s)
    return ''.join(out)


def _load_dict():
    global _DICT, _DICT_TRIED
    with _LOCK:
        if _DICT is not None:
            return _DICT
        if _DICT_TRIED:
            return {}
        _DICT_TRIED = True
        d = {}
        try:
            op = gzip.open(DICT_GZ, 'rt', encoding='utf-8', errors='ignore') if os.path.exists(DICT_GZ) else None
            if not op:
                return {}
            with op:
                for line in op:
                    if not line or line.startswith(';;;'):
                        continue
                    if '#' in line:
                        line = line.split('#', 1)[0]
                    parts = line.split()
                    if len(parts) < 2:
                        continue
                    w = parts[0].lower()
                    if '(' in w:          # a(2) 这类备选读音
                        continue
                    if w in d:
                        continue
                    ph = _arpa_to_romaji(' '.join(parts[1:]))
                    if ph:
                        d[w] = ph
        except Exception:
            pass
        _DICT = d
        return d


_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]*")
_VOWELS = 'aeiouy'


def _en_phon(text):
    d = _load_dict()
    if not d:
        return None
    words = _WORD_RE.findall(text)
    if not words:
        return None
    out = []
    known = 0
    total = 0
    for w in words:
        lw = w.lower().strip("'-")
        if not lw:
            continue
        total += 1
        ipa = d.get(lw)
        if ipa:
            known += 1
            out.append(ipa)
        else:
            out.append(lw)
    if total == 0:
        return None
    if known / total < 0.55 or known < 1:
        return None
    return ' '.join(out)


# ----------------------------------------------------------------------------
# 日语：假名 -> 赫本式罗马音
# ----------------------------------------------------------------------------
_KANA = {
    'あ': 'a', 'い': 'i', 'う': 'u', 'え': 'e', 'お': 'o',
    'か': 'ka', 'き': 'ki', 'く': 'ku', 'け': 'ke', 'こ': 'ko',
    'さ': 'sa', 'し': 'shi', 'す': 'su', 'せ': 'se', 'そ': 'so',
    'た': 'ta', 'ち': 'chi', 'つ': 'tsu', 'て': 'te', 'と': 'to',
    'な': 'na', 'に': 'ni', 'ぬ': 'nu', 'ね': 'ne', 'の': 'no',
    'は': 'ha', 'ひ': 'hi', 'ふ': 'fu', 'へ': 'he', 'ほ': 'ho',
    'ま': 'ma', 'み': 'mi', 'む': 'mu', 'め': 'me', 'も': 'mo',
    'や': 'ya', 'ゆ': 'yu', 'よ': 'yo',
    'ら': 'ra', 'り': 'ri', 'る': 'ru', 'れ': 're', 'ろ': 'ro',
    'わ': 'wa', 'ゐ': 'i', 'ゑ': 'e', 'を': 'o', 'ん': 'n',
    'が': 'ga', 'ぎ': 'gi', 'ぐ': 'gu', 'げ': 'ge', 'ご': 'go',
    'ざ': 'za', 'じ': 'ji', 'ず': 'zu', 'ぜ': 'ze', 'ぞ': 'zo',
    'だ': 'da', 'ぢ': 'ji', 'づ': 'zu', 'で': 'de', 'ど': 'do',
    'ば': 'ba', 'び': 'bi', 'ぶ': 'bu', 'べ': 'be', 'ぼ': 'bo',
    'ぱ': 'pa', 'ぴ': 'pi', 'ぷ': 'pu', 'ぺ': 'pe', 'ぽ': 'po',
    'ぁ': 'a', 'ぃ': 'i', 'ぅ': 'u', 'ぇ': 'e', 'ぉ': 'o',
    'ゃ': 'ya', 'ゅ': 'yu', 'ょ': 'yo', 'ゎ': 'wa',
    'ゔ': 'vu', 'ゕ': 'ka', 'ゖ': 'ke',
    'ア': 'a', 'イ': 'i', 'ウ': 'u', 'エ': 'e', 'オ': 'o',
    'カ': 'ka', 'キ': 'ki', 'ク': 'ku', 'ケ': 'ke', 'コ': 'ko',
    'サ': 'sa', 'シ': 'shi', 'ス': 'su', 'セ': 'se', 'ソ': 'so',
    'タ': 'ta', 'チ': 'chi', 'ツ': 'tsu', 'テ': 'te', 'ト': 'to',
    'ナ': 'na', 'ニ': 'ni', 'ヌ': 'nu', 'ネ': 'ne', 'ノ': 'no',
    'ハ': 'ha', 'ヒ': 'hi', 'フ': 'fu', 'ヘ': 'he', 'ホ': 'ho',
    'マ': 'ma', 'ミ': 'mi', 'ム': 'mu', 'メ': 'me', 'モ': 'mo',
    'ヤ': 'ya', 'ユ': 'yu', 'ヨ': 'yo',
    'ラ': 'ra', 'リ': 'ri', 'ル': 'ru', 'レ': 're', 'ロ': 'ro',
    'ワ': 'wa', 'ヰ': 'i', 'ヱ': 'e', 'ヲ': 'o', 'ン': 'n',
    'ガ': 'ga', 'ギ': 'gi', 'グ': 'gu', 'ゲ': 'ge', 'ゴ': 'go',
    'ザ': 'za', 'ジ': 'ji', 'ズ': 'zu', 'ゼ': 'ze', 'ゾ': 'zo',
    'ダ': 'da', 'ヂ': 'ji', 'ヅ': 'zu', 'デ': 'de', 'ド': 'do',
    'バ': 'ba', 'ビ': 'bi', 'ブ': 'bu', 'ベ': 'be', 'ボ': 'bo',
    'パ': 'pa', 'ピ': 'pi', 'プ': 'pu', 'ペ': 'pe', 'ポ': 'po',
    'ァ': 'a', 'ィ': 'i', 'ゥ': 'u', 'ェ': 'e', 'ォ': 'o',
    'ャ': 'ya', 'ュ': 'yu', 'ョ': 'yo', 'ヮ': 'wa',
    'ヴ': 'vu', 'ヵ': 'ka', 'ヶ': 'ke',
    'ー': 'ー', '〜': '〜', '～': '～', '・': ' ',
}
_KANA_SMALL_Y = set('ゃゅょャュョ')
_KANA_TSU = set('っッ')
_KANA_SET = set(_KANA.keys()) | _KANA_TSU


_KAKASI = None
_KAKASI_TRIED = False
_PARTICLE_WA_WORDS = {'は', 'のは', 'では', 'には', 'とは', 'からは', 'までは', 'へは', 'こんにちは', 'こんばんは'}


def _load_kakasi():
    """懒加载 pykakasi（自带离线汉字读音词典，打包在 EXE 内）。"""
    global _KAKASI, _KAKASI_TRIED
    with _LOCK:
        if _KAKASI is not None:
            return _KAKASI
        if _KAKASI_TRIED:
            return None
        _KAKASI_TRIED = True
        try:
            import sys
            for cand in (paths.resource_path('_asrpkgs'), os.path.join(getattr(paths, 'SOURCE_DIR', ''), '_asrpkgs')):
                if cand and os.path.isdir(cand) and cand not in sys.path:
                    sys.path.insert(0, cand)
            import pykakasi
            _KAKASI = pykakasi.kakasi()
        except Exception:
            _KAKASI = None
        return _KAKASI


def _ja_phon_full(text):
    """日语整句（含汉字）转赫本式罗马音，输出纯 ASCII 拉丁字母。"""
    k = _load_kakasi()
    if k is None:
        return None
    try:
        items = k.convert(text)
    except Exception:
        return None
    parts = []
    for it in items:
        orig = str(it.get('orig') or '')
        if not orig.strip():
            parts.append(' ')
            continue
        rj = it.get('hepburn') or orig
        if orig == 'を':
            rj = 'o'
        elif orig == 'は':
            rj = 'wa'
        elif orig in _PARTICLE_WA_WORDS:
            rj = str(rj or '')
            if rj.endswith('ha'):
                rj = rj[:-2] + 'wa'
        elif orig == 'へ':
            rj = 'e'
        rj = str(rj).strip()
        if not rj:
            continue
        if not re.search(r'[A-Za-z0-9]', rj):
            if rj in ('.', ',', '!', '?', ':', ';', '-', "'"):
                parts.append(rj)
            else:
                parts.append(' ')
            continue
        parts.append(' ' + rj + ' ')
    s = ''.join(parts)
    s = re.sub(r'\s+', ' ', s)
    s = re.sub(r'\s+([,.!?;:])', r'\1', s)
    s = re.sub(r'[^\x00-\x7F]+', ' ', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s or None


def _kana_run(run):
    """一段连续假名 -> 罗马音"""
    out = []
    i = 0
    n = len(run)
    while i < n:
        ch = run[i]
        if ch in _KANA_TSU:
            # 促音：双写下一个辅音开头
            nxt = run[i + 1] if i + 1 < n else ''
            rn = _KANA.get(nxt, '')
            if rn and rn[0] not in 'aiueo':
                out.append(rn[0])
            else:
                out.append('っ')
            i += 1
            continue
        if ch == 'ー' or ch == '〜' or ch == '～':
            # 长音符：延长前一个元音
            prev = out[-1] if out else ''
            if ch == 'ー':
                m = re.search(r'([aeiou])$', prev)
                out.append(m.group(1) if m else '-')
            else:
                out.append('~')
            i += 1
            continue
        if ch in _KANA_SMALL_Y and i > 0:
            out.append(_KANA[ch])
            i += 1
            continue
        base = _KANA.get(ch)
        if base is None:
            out.append(ch)
            i += 1
            continue
        # 拗音：きゃ/しゅ/ちょ 等
        if i + 1 < n and run[i + 1] in _KANA_SMALL_Y and base.endswith('i'):
            y = _KANA[run[i + 1]]
            stem = base[:-1]
            if stem == 'sh':
                out.append('sh' + y)
            elif stem == 'ch':
                out.append('ch' + y)
            elif stem == 'j':
                out.append('j' + y)
            else:
                out.append(stem + y)
            i += 2
            continue
        out.append(base)
        i += 1
    s = ''.join(out)
    # は 作助词读 wa、へ 读 e、を 读 o（赫本式按发音写）
    s = re.sub(r'(^|\s)ha(?=\s|$)', r'\1wa', s)
    s = re.sub(r'(^|\s)he(?=\s|$)', r'\1e', s)
    return s


def _ja_phon(text):
    # 优先用日语读音词典把汉字也一起转成拉丁罗马音（全句纯拉丁字母）
    full = _ja_phon_full(text)
    if full and re.search(r'[A-Za-z]', full):
        return full
    if not any(ch in _KANA_SET for ch in text):
        return None
    # 连续假名（含促音/长音）成段转写；汉字/英文原样保留
    parts = []
    buf = []
    kana_any = False
    for ch in text:
        if ch in _KANA_SET or ch in 'ー':
            buf.append(ch)
            kana_any = True
        else:
            if buf:
                parts.append(_kana_run(''.join(buf)))
                buf = []
            parts.append(ch)
    if buf:
        parts.append(_kana_run(''.join(buf)))
    if not kana_any:
        return None
    s = re.sub(r'\s+', ' ', ''.join(parts)).strip()
    if len(re.findall(r'[a-z]{2,}', s)) < 2 and not re.search(r'[a-z]{3,}', s):
        return None
    return s


# ----------------------------------------------------------------------------
# 韩语：谚文 -> 国语罗马字
# ----------------------------------------------------------------------------
_HANGUL_CHO = ['g', 'kk', 'n', 'd', 'tt', 'r', 'm', 'b', 'pp', 's', 'ss', '', 'j', 'jj', 'ch', 'k', 't', 'p', 'h']
_HANGUL_JUNG = ['a', 'ae', 'ya', 'yae', 'eo', 'e', 'yeo', 'ye', 'o', 'wa', 'wae', 'oe', 'yo', 'u', 'wo', 'we', 'wi', 'yu', 'eu', 'ui', 'i']
_HANGUL_JONG = ['', 'g', 'kk', 'gs', 'n', 'nj', 'nh', 'd', 'l', 'lg', 'lm', 'lb', 'ls', 'lt', 'lp', 'lh', 'm', 'b', 'bs', 's', 'ss', 'ng', 'j', 'ch', 'k', 't', 'p', 'h']
_HANGUL_RE = re.compile(r'[\uac00-\ud7a3]+')


def _ko_run(run):
    comps = []
    for ch in run:
        code = ord(ch) - 0xAC00
        comps.append([_HANGUL_CHO[code // 588], _HANGUL_JUNG[(code % 588) // 28], _HANGUL_JONG[code % 28]])
    n = len(comps)
    for i in range(n):
        cho, jung, jong = comps[i]
        if not jong:
            continue
        nxt_cho = comps[i + 1][0] if i + 1 < n else None
        # 连音：后字无声母时，当前字终声移到后字（如 좋아 → joa）
        if nxt_cho == '':
            moved = {'g': 'g', 'k': 'g', 'kk': 'g', 'l': 'r', 'b': 'b', 'p': 'b', 'd': 'd', 't': 'd',
                     's': 's', 'ss': 's', 'j': 'j', 'ch': 'j', 'n': 'n', 'm': 'm', 'ng': 'ng'}
            if jong in moved:
                comps[i + 1][0] = moved[jong]
                comps[i][2] = ''
            elif jong == 'nh':
                # ㄶ 后接元音：ㄴ 保留，ㅎ 脱落（괜찮아 -> gwaenchana）
                comps[i][2] = 'n'
            else:
                # ㅎ 后接元音不发音（좋아 -> joa）
                comps[i][2] = ''
            continue
        # 流音化 / 鼻音化简化
        if jong in ('g', 'k', 'kk', 'ng') and nxt_cho == 'r':
            comps[i][2] = 'ng'
        elif jong == 'n' and nxt_cho == 'r':
            comps[i][2] = 'll'
            comps[i + 1][0] = ''
        elif jong == 'l' and nxt_cho == 'n':
            comps[i][2] = 'l'
            comps[i + 1][0] = 'l'
        elif jong == 'l' and nxt_cho == 'r':
            comps[i + 1][0] = 'l'
    return ''.join(a + b + c for a, b, c in comps)


def _ko_phon(text):
    if not _HANGUL_RE.search(text):
        return None
    def sub(m):
        return ' ' + _ko_run(m.group(0)) + ' '
    s = _HANGUL_RE.sub(sub, text)
    s = re.sub(r'\s+', ' ', s).strip()
    return s or None


# ----------------------------------------------------------------------------
# 西里尔 / 希腊 -> 拉丁转写
# ----------------------------------------------------------------------------
_CYR = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ё': 'yo', 'ж': 'zh', 'з': 'z',
    'и': 'i', 'й': 'y', 'к': 'k', 'л': 'l', 'м': 'm', 'н': 'n', 'о': 'o', 'п': 'p', 'р': 'r',
    'с': 's', 'т': 't', 'у': 'u', 'ф': 'f', 'х': 'kh', 'ц': 'ts', 'ч': 'ch', 'ш': 'sh', 'щ': 'shch',
    'ъ': '', 'ы': 'y', 'ь': '', 'э': 'e', 'ю': 'yu', 'я': 'ya',
    'є': 'ye', 'і': 'i', 'ї': 'yi', 'ґ': 'g',
    'А': 'A', 'Б': 'B', 'В': 'V', 'Г': 'G', 'Д': 'D', 'Е': 'E', 'Ё': 'Yo', 'Ж': 'Zh', 'З': 'Z',
    'И': 'I', 'Й': 'Y', 'К': 'K', 'Л': 'L', 'М': 'M', 'Н': 'N', 'О': 'O', 'П': 'P', 'Р': 'R',
    'С': 'S', 'Т': 'T', 'У': 'U', 'Ф': 'F', 'Х': 'Kh', 'Ц': 'Ts', 'Ч': 'Ch', 'Ш': 'Sh', 'Щ': 'Shch',
    'Ъ': '', 'Ы': 'Y', 'Ь': '', 'Э': 'E', 'Ю': 'Yu', 'Я': 'Ya',
    'Є': 'Ye', 'І': 'I', 'Ї': 'Yi', 'Ґ': 'G',
}
_CYR_RE = re.compile(r'[\u0400-\u04ff]+')

_GREK = {
    'α': 'a', 'β': 'v', 'γ': 'g', 'δ': 'd', 'ε': 'e', 'ζ': 'z', 'η': 'i', 'θ': 'th', 'ι': 'i',
    'κ': 'k', 'λ': 'l', 'μ': 'm', 'ν': 'n', 'ξ': 'x', 'ο': 'o', 'π': 'p', 'ρ': 'r', 'σ': 's',
    'ς': 's', 'τ': 't', 'υ': 'y', 'φ': 'f', 'χ': 'ch', 'ψ': 'ps', 'ω': 'o',
    'Α': 'A', 'Β': 'V', 'Γ': 'G', 'Δ': 'D', 'Ε': 'E', 'Ζ': 'Z', 'Η': 'I', 'Θ': 'Th', 'Ι': 'I',
    'Κ': 'K', 'Λ': 'L', 'Μ': 'M', 'Ν': 'N', 'Ξ': 'X', 'Ο': 'O', 'Π': 'P', 'Ρ': 'R', 'Σ': 'S',
    'Τ': 'T', 'Υ': 'Y', 'Φ': 'F', 'Χ': 'Ch', 'Ψ': 'Ps', 'Ω': 'O',
}
_GREK_RE = re.compile(r'[\u0370-\u03ff]+')


def _cyr_phon(text):
    if not _CYR_RE.search(text):
        return None
    s = ''.join(_CYR.get(ch, ch) for ch in text)
    s = re.sub(r'\s+', ' ', s).strip()
    return s or None


def _grek_phon(text):
    if not _GREK_RE.search(text):
        return None
    s = ''.join(_GREK.get(ch, ch) for ch in text)
    s = re.sub(r'\s+', ' ', s).strip()
    return s or None


# ----------------------------------------------------------------------------
# 常见拉丁字母语种（葡/西/法/德/意/越/印尼/土耳其/波兰/荷兰/北欧/捷/匈/罗等）
# 轻量规则音译（纯离线、不联网；给中文用户跟读用的拉丁近似音）
# ----------------------------------------------------------------------------
import unicodedata as _ud

_RE_LATIN_ANY = re.compile(r'[A-Za-z\u00c0-\u024f\u1e00-\u1eff]')
# 语种特征字符（出现即大概率判定）
_LATIN_MARKERS = [
    ('vi', 3.0, re.compile(r'[ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]')),
    ('pt', 2.0, re.compile(r'[ãõ]')),
    ('es', 3.0, re.compile(r'[ñ¿¡]')),
    ('fr', 1.2, re.compile(r'[œëîïûÿ]')),
    ('de', 0.6, re.compile(r'[äöüß]')),
    ('it', 1.5, re.compile(r'[ìòù]')),
    ('tr', 3.0, re.compile(r'[ğışİ]')),
    ('pl', 3.0, re.compile(r'[ąćęłńśźż]')),
    ('cs', 2.0, re.compile(r'[ěščřůťďň]')),
    ('hu', 3.0, re.compile(r'[őű]')),
    ('ro', 2.5, re.compile(r'[ăâîșțşţ]')),
    ('sv', 1.0, re.compile(r'[å]')),
    ('da', 1.0, re.compile(r'[æø]')),
    ('no', 1.0, re.compile(r'[æø]')),
    ('fi', 0.5, re.compile(r'[äö]')),
]
_LATIN_STOP = {
    'pt': {'não', 'você', 'que', 'para', 'uma', 'com', 'meu', 'minha', 'amor', 'baile', 'noite', 'dia', 'ela', 'ele', 'vai', 'tá', 'pra', 'tudo', 'só', 'mais', 'coração', 'quero', 'bem', 'sem', 'por', 'dos', 'das', 'como', 'vem', 'solta', 'putaria', 'muito', 'dessa', 'essa', 'esse', 'isso', 'mina', 'fode', 'seu', 'sua', 'não', 'sim'},
    'es': {'que', 'por', 'para', 'con', 'como', 'amor', 'noche', 'corazón', 'mi', 'tu', 'una', 'los', 'las', 'del', 'pero', 'todo', 'sin', 'más', 'yo', 'ella', 'él', 'baile', 'quiero', 'lo', 'el', 'otro', 'diga', 'aunque', 'tiempo', 'quiera', 'hola', 'mundo', 'te', 'amo', 'eres', 'vida'},
    'fr': {'que', 'les', 'des', 'une', 'pour', 'dans', 'avec', 'je', 'tu', 'moi', 'toi', 'pas', 'plus', 'sur', 'mais', 'amour', 'nuit', 'tout', 'comme', 'est', 'et', 'toujours', 'suis', 'sont'},
    'de': {'ich', 'du', 'nicht', 'und', 'ist', 'mit', 'wir', 'ein', 'eine', 'der', 'die', 'das', 'liebe', 'nacht', 'alles', 'wie', 'aber', 'mein', 'dein', 'dich', 'bin', 'bist'},
    'it': {'che', 'non', 'una', 'per', 'amore', 'sono', 'con', 'come', 'più', 'mia', 'mio', 'tutto', 'notte', 'della', 'delle', 'gli', 'mi', 'ti', 'sei', 'sempre', 'amo'},
    'vi': {'em', 'anh', 'yêu', 'không', 'một', 'hai', 'ba', 'bốn', 'năm', 'rồi', 'nói', 'mình', 'uống', 'đừng', 'chi', 'và', 'của', 'là', 'có', 'như'},
    'id': {'yang', 'dan', 'aku', 'kamu', 'cinta', 'tidak', 'untuk', 'dengan', 'ini', 'itu', 'kita', 'di', 'ke', 'dari', 'akan', 'tak', 'hati', 'rindu'},
    'tr': {'sen', 'ben', 'aşk', 'sevgi', 'bu', 'bir', 've', 'için', 'beni', 'seni', 'kalbim', 'gece', 'gündüz', 'yok', 'var', 'değil', 'gibi', 'seviyorum'},
    'pl': {'nie', 'jest', 'kocham', 'ciebie', 'się', 'tak', 'jak', 'dla', 'mnie', 'twoje', 'serce', 'noc', 'dzień', 'w', 'na', 'z', 'to'},
    'nl': {'ik', 'jij', 'niet', 'van', 'een', 'liefde', 'met', 'voor', 'zijn', 'het', 'dat', 'maar', 'mijn', 'jouw', 'nacht', 'dag', 'hou'},
    'sv': {'jag', 'du', 'inte', 'och', 'är', 'kärlek', 'det', 'att', 'som', 'för', 'med', 'min', 'din', 'natt', 'dag', 'älskar'},
    'no': {'jeg', 'du', 'ikke', 'og', 'er', 'kjærlighet', 'det', 'at', 'som', 'for', 'med', 'min', 'din', 'natt', 'dag'},
    'da': {'jeg', 'du', 'ikke', 'og', 'er', 'kærlighed', 'det', 'at', 'som', 'for', 'med', 'min', 'din', 'nat', 'dag'},
    'fi': {'minä', 'sinä', 'en', 'ja', 'on', 'rakkaus', 'se', 'että', 'mutta', 'minun', 'sinun', 'yö', 'päivä'},
    'cs': {'já', 'ty', 'ne', 'a', 'je', 'láska', 'to', 'že', 'ale', 'můj', 'tvůj', 'noc', 'den', 'jako'},
    'sk': {'ja', 'ty', 'nie', 'a', 'je', 'láska', 'to', 'že', 'ale', 'môj', 'tvoj', 'noc', 'deň', 'ako'},
    'hu': {'én', 'te', 'nem', 'és', 'van', 'szerelem', 'az', 'hogy', 'de', 'éjszaka', 'nap', 'szeretlek', 'téged'},
    'ro': {'eu', 'tu', 'nu', 'și', 'este', 'iubire', 'asta', 'că', 'dar', 'meu', 'tău', 'noapte', 'zi', 'ca', 'iubesc'},
}
_WORD_SPLIT = re.compile(r"[a-zà-ÿœæøłđðþßı\u1e00-\u1eff']+", re.I)


_EN_FUNC_EXCL = {
    'the', 'and', 'not', 'for', 'you', 'are', 'was', 'but', 'all', 'can', 'out', 'now',
    'how', 'who', 'why', 'one', 'our', 'his', 'her', 'she', 'say', 'get', 'got', 'let',
}
_EN_COMMON_WORDS = {
    'the', 'and', 'you', 'to', 'of', 'in', 'my', 'me', 'we', 'is', 'it', 'that', 'this',
    'for', 'with', 'as', 'on', 'be', 'are', 'was', 'not', 'no', 'so', 'at', 'by', 'or',
    'i', 'a', 'an', 'your', 'our', 'he', 'she', 'they', 'them', 'us', 'will', 'would',
    'can', 'could', 'just', 'like', 'know', 'go', 'going', 'down', 'up', 'out', 'now',
    'never', 'time', 'day', 'night', 'world', 'love', 'heart', 'life', 'away', 'back',
}


def _latin_stop_inter(words, stop):
    return set(w for w in (words & stop) if len(w) >= 3 and w not in _EN_FUNC_EXCL)


def _detect_latin_lang(text):
    t = str(text or '')
    low = t.lower()
    best, best_sc = None, 0.0
    for code, wgt, rx in _LATIN_MARKERS:
        hits = len(rx.findall(t))
        if not hits:
            continue
        sc = hits * wgt
        if sc > best_sc:
            best, best_sc = code, sc
    words = set(w.lower().strip("'") for w in _WORD_SPLIT.findall(low))
    words.discard('')
    is_ascii_latin = not bool(re.search(r'[^\x00-\x7f]', t))
    en_hits = len(words & _EN_COMMON_WORDS)
    # 停用词命中权重大于特征字符；排除 1–2 字母泛化词及英文高频功能词，防止英文被 to/in 推成 pl/cs
    for code, stop in _LATIN_STOP.items():
        inter = _latin_stop_inter(words, stop)
        if not inter:
            continue
        if is_ascii_latin and len(inter) < 2 and not best:
            continue
        sc = len(inter) * 4.0 + (1.5 if best == code else 0.0)
        if sc > best_sc:
            best, best_sc = code, sc
    if is_ascii_latin and not best_sc:
        non_en_strong = sum(1 for stop in _LATIN_STOP.values() if len(_latin_stop_inter(words, stop)) >= 2)
        if _en_phon(t) and (en_hits >= 1 or non_en_strong == 0):
            return 'en'
        if best and best_sc >= 6.0 and en_hits == 0:
            return best
        return 'en'
    if best and best_sc >= 0.8:
        return best
    return 'en'


_SPECIAL_MAP = {
    'ß': 'ss', 'ẞ': 'SS', 'æ': 'ae', 'Æ': 'AE', 'ø': 'oe', 'Ø': 'OE', 'œ': 'e', 'Œ': 'E',
    'ł': 'w', 'Ł': 'W', 'đ': 'd', 'Đ': 'D', 'ð': 'd', 'Ð': 'D', 'þ': 'th', 'Þ': 'TH',
    'ı': 'u', 'İ': 'I', 'ħ': 'h', 'ŋ': 'ng', 'ħ': 'h', 'ƀ': 'b', 'ŧ': 't',
}


def _strip_dia(s):
    s = ''.join(_SPECIAL_MAP.get(ch, ch) for ch in str(s or ''))
    return ''.join(ch for ch in _ud.normalize('NFD', s) if _ud.category(ch) != 'Mn')


def _apply_phon_rules(s, rules):
    for pat, rep in rules:
        s = re.sub(pat, rep, s)
    return s


_LATIN_RULES = {
    'pt': [
        (r'ção', 'sang'), (r'ções', 'soins'), (r'ão', 'ang'), (r'õe', 'oin'), (r'ã', 'an'), (r'õ', 'on'),
        (r'ç', 's'), (r'nh', 'ny'), (r'lh', 'ly'), (r'ch', 'sh'), (r'x', 'sh'), (r'j', 'zh'),
        (r'g(?=[ei])', 'zh'), (r'gu(?=[ei])', 'g'), (r'qu', 'k'), (r'c(?=[ei])', 's'),
        (r'rr', 'h'), (r'^r', 'h'), (r'([aeiou])r(?![aeiou])', r'\1h'), (r's(?=[bcdfglmnpqtvxz])', 'sh'),
        (r'ou', 'ou'), (r'e(?=s$)', 'i'), (r'o(?=s$)', 'u'),
    ],
    'es': [
        (r'ñ', 'ny'), (r'ç', 's'), (r'll', 'y'), (r'j', 'h'), (r'g(?=[ei])', 'h'), (r'c(?=[ei])', 's'),
        (r'qu', 'k'), (r'gu(?=[ei])', 'g'), (r'v', 'b'), (r'z', 's'), (r'h', ''), (r'ch', 'ch'),
        (r'rr', 'rr'), (r'y(?=$|[^aeiou])', 'i'),
    ],
    'fr': [
        (r'œ', 'e'), (r'ç', 's'), (r'eau', 'o'), (r'au', 'o'), (r'ou', 'u'), (r'oi', 'wa'),
        (r'ai', 'e'), (r'ei', 'e'), (r'eu', 'e'), (r'ch', 'sh'), (r'gn', 'ny'), (r'qu', 'k'),
        (r'ph', 'f'), (r'j', 'zh'), (r'g(?=[ei])', 'zh'), (r'c(?=[ei])', 's'), (r'ill', 'iy'),
        (r'[stdxz](?=$)', ''), (r'e(?=$)', ''), (r's(?=[bcdfglmnpqtv])', ''),
    ],
    'de': [
        (r'sch', 'sh'), (r'ch', 'kh'), (r'ck', 'k'), (r'qu', 'kv'), (r'w', 'v'), (r'v', 'f'),
        (r'z', 'ts'), (r'j', 'y'), (r'ie', 'i'), (r'ei', 'ai'), (r'eu', 'oi'), (r'äu', 'oi'),
        (r'^sp', 'shp'), (r'^st', 'sht'), (r'tz', 'ts'), (r'ß', 'ss'),
    ],
    'it': [
        (r'gli', 'lyi'), (r'gn', 'ny'), (r'ch', 'k'), (r'gh', 'g'), (r'ci', 'chi'), (r'ce', 'che'),
        (r'gi', 'ji'), (r'ge', 'je'), (r'sc(?=[ei])', 'sh'), (r'z', 'ts'), (r'qu', 'k'),
        (r'c(?=[aeou])', 'k'), (r'h', ''),
    ],
    'tr': [
        (r'ç', 'ch'), (r'ş', 'sh'), (r'ğ', ''), (r'ı', 'u'), (r'ö', 'oe'), (r'ü', 'ue'),
        (r'c', 'j'), (r'y', 'y'), (r'ş', 'sh'),
    ],
    'pl': [
        (r'ą', 'on'), (r'ę', 'en'), (r'ł', 'w'), (r'ś', 'sh'), (r'ź', 'zh'), (r'ż', 'zh'), (r'ć', 'ch'),
        (r'ń', 'ny'), (r'ó', 'u'), (r'sz', 'sh'), (r'cz', 'ch'), (r'rz', 'zh'), (r'dź', 'j'), (r'dż', 'j'),
        (r'dz', 'dz'), (r'w', 'v'), (r'j', 'y'), (r'ch', 'kh'), (r'c', 'ts'),
    ],
    'nl': [
        (r'ij', 'ei'), (r'oe', 'u'), (r'eu', 'eu'), (r'ui', 'ui'), (r'ou', 'au'), (r'aa', 'a'),
        (r'ee', 'e'), (r'oo', 'o'), (r'uu', 'u'), (r'sch', 'skh'), (r'ch', 'kh'), (r'g', 'kh'),
        (r'j', 'y'), (r'w', 'v'), (r'c', 'k'), (r'q', 'k'),
    ],
    'sv': [
        (r'sj', 'sh'), (r'skj', 'sh'), (r'stj', 'sh'), (r'tj', 'sh'), (r'k(?=[eiyäö])', 'sh'),
        (r'j', 'y'), (r'w', 'v'), (r'ö', 'oe'), (r'ä', 'ae'), (r'å', 'o'), (r'c', 'k'), (r'z', 's'),
    ],
    'no': [
        (r'kj', 'sh'), (r'tj', 'sh'), (r'skj', 'sh'), (r'j', 'y'), (r'w', 'v'),
        (r'ø', 'oe'), (r'æ', 'ae'), (r'å', 'o'), (r'c', 'k'), (r'z', 's'),
    ],
    'da': [
        (r'kj', 'sh'), (r'tj', 'sh'), (r'skj', 'sh'), (r'j', 'y'), (r'w', 'v'),
        (r'ø', 'oe'), (r'æ', 'ae'), (r'å', 'o'), (r'c', 'k'), (r'z', 's'),
    ],
    'fi': [(r'ä', 'ae'), (r'ö', 'oe'), (r'y', 'u'), (r'j', 'y'), (r'w', 'v'), (r'c', 'k'), (r'z', 's')],
    'cs': [
        (r'ch', 'kh'), (r'ř', 'rzh'), (r'š', 'sh'), (r'ž', 'zh'), (r'č', 'ch'), (r'ě', 'e'),
        (r'ů', 'u'), (r'ň', 'ny'), (r'ť', 't'), (r'ď', 'd'), (r'j', 'y'), (r'c', 'ts'), (r'w', 'v'),
    ],
    'sk': [
        (r'ch', 'kh'), (r'š', 'sh'), (r'ž', 'zh'), (r'č', 'ch'), (r'ľ', 'ly'), (r'ĺ', 'l'),
        (r'ň', 'ny'), (r'ť', 't'), (r'ď', 'd'), (r'j', 'y'), (r'c', 'ts'), (r'w', 'v'),
    ],
    'hu': [
        (r'sz', 's'), (r'zs', 'zh'), (r'cs', 'ch'), (r'gy', 'dy'), (r'ly', 'y'), (r'ny', 'ny'),
        (r'ty', 'ty'), (r's', 'sh'), (r'j', 'y'), (r'c', 'ts'), (r'ő', 'oe'), (r'ű', 'ue'),
    ],
    'ro': [
        (r'ș', 'sh'), (r'ş', 'sh'), (r'ț', 'ts'), (r'ţ', 'ts'), (r'ă', 'a'), (r'â', 'i'), (r'î', 'i'),
        (r'ci', 'chi'), (r'ce', 'che'), (r'ghi', 'gi'), (r'ghe', 'ge'), (r'ch', 'k'), (r'gh', 'g'),
        (r'j', 'zh'),
    ],
    'id': [(r'sy', 'sh'), (r'kh', 'kh'), (r'ng', 'ng'), (r'ny', 'ny'), (r'c', 'ch'), (r'j', 'j')],
    'ms': [(r'sy', 'sh'), (r'kh', 'kh'), (r'ng', 'ng'), (r'ny', 'ny'), (r'c', 'ch'), (r'j', 'j')],
    'vi': [(r'đ', 'd'), (r'Đ', 'D')],
}


def _latin_phon(text, lang=None):
    t = str(text or '').strip()
    if not t or not _RE_LATIN_ANY.search(t):
        return None
    lang = lang or _detect_latin_lang(t)
    s = t.lower()
    # 先处理语言特有字母/组合，再统一去变音符号
    if lang == 'vi':
        s = s.replace('đ', 'd')
    rules = _LATIN_RULES.get(lang)
    if rules:
        s = _apply_phon_rules(s, rules)
    s = _strip_dia(s)
    # 清理规则产生的非法字符，保留基础拉丁与标点/空格
    s = re.sub(r"[^a-z0-9\s',.!?;:\-]", '', s)
    s = re.sub(r'[ \t]+', ' ', s).strip()
    s = re.sub(r'\s+([,.!?;:])', r'\1', s)
    if not s or not re.search(r'[a-z]{1,}', s):
        return None
    # 纯英文/印尼等规则未改变且无变音符号时也允许返回（调用方会避免原样重复）
    return s


# ----------------------------------------------------------------------------
# 对外入口
# ----------------------------------------------------------------------------
_JA_RE = re.compile(r'[\u3040-\u30ff]')

# 制作信息/信用行（支持「作词 林俊杰」空格分隔与「作词: xx」冒号分隔，单字词/曲须带冒号防误伤歌词）
_CREDIT_KW = (
    r'(?:作词|作詞|作曲|编曲|編曲|填词|填詞|作词作曲|作詞作曲|詞曲|词曲|混音|母带|母帶|录音|錄音|录音师|錄音師|混音师|'
    r'制作人|製作人|制作|製作|监制|監製|出品人|出品|发行|發行|统筹|統籌|企划|企劃|策划|策劃|宣推|宣推统筹|封面|海报|設計|设计|文案|'
    r'和声编写|和聲編寫|和声|和聲|弦乐|弦樂|吉他|贝斯|贝司|鼓手|鼓|钢琴|鋼琴|键盘|鍵盤|笛子|二胡|古筝|古箏|'
    r'原唱|演唱|翻唱|OP|SP|Lyrics?|Composer|Arranger|Arrangement|Producer|Produced|Music|Vocals?|Guitar|Bass|Drums?|Keyboards?|'
    r'Mixed\s+by|Mastered\s+by|Written\s+by|Composed\s+by)'
)


def is_credit_line(text):
    """判断是否为作词/作曲/制作人员等信用信息行（此类行不注音，phonetics 对应位置给 None）。"""
    s = str(text or '').strip()
    if not s or len(s) > 48:
        return False
    s = re.sub(r'^[（(\[【]+\s*|\s*[)）\]】]+$', '', s).strip()
    if re.match(_CREDIT_KW + r'\s*(?:[:：/／\-–—]|\s+)\s*\S', s, re.I):
        # 排除「编曲太棒了我们一起唱」这类长句误判：信用行右侧一般为人名/团队（较短、无句末标点）
        tail = re.split(r'[:：/／\-–—]|\s+', s, maxsplit=1)[-1].strip()
        if len(s) <= 30 and not re.search(r'[。！？!?，,；;]{2,}', s):
            return True
    if re.match(r'^(?:词|曲|词作|曲作|唢呐|笛|箫|琵琶|民乐)\s*[:：]\s*\S', s):
        return True
    if re.match(r'.*(?:本字幕由|AI语音识别技术生成|AI技术生成|智能字幕由|字幕by|字幕\s*by|仅供学习交流).*$', s, re.I):
        return True
    return False
_KO_RE = re.compile(r'[\uac00-\ud7a3]')
_KOMMA_RE = re.compile(r'[\u4e00-\u9fff]')
_PINYIN_MOD = None
_PINYIN_TRIED = False


def _load_pinyin():
    global _PINYIN_MOD, _PINYIN_TRIED
    if _PINYIN_MOD is not None or _PINYIN_TRIED:
        return _PINYIN_MOD
    _PINYIN_TRIED = True
    try:
        import sys
        for cand in (os.path.join(getattr(paths, 'SOURCE_DIR', ''), '_vendor'),
                     paths.resource_path('_vendor')):
            if cand and os.path.isdir(cand) and cand not in sys.path:
                sys.path.insert(0, cand)
        from pypinyin import lazy_pinyin, Style
        _PINYIN_MOD = (lazy_pinyin, Style)
    except Exception:
        _PINYIN_MOD = None
    return _PINYIN_MOD


def _zh_pinyin(text):
    """中文整句 -> 拼音（带声调，空格分隔，标点保留为分隔）。逐字对齐汉字字符个数。"""
    mod = _load_pinyin()
    if mod is None:
        return None
    lazy_pinyin, Style = mod
    out = []
    for ch in (text or ''):
        if '\u4e00' <= ch <= '\u9fff' or ch in '〇々':
            got = None
            try:
                got = lazy_pinyin(ch, style=Style.TONE)
            except Exception:
                got = None
            out.append(' '.join([x for x in (got or []) if x]) if got else ch)
        out.append(' ')
    res = re.sub(r'\s+', ' ', ''.join(out)).strip()
    return res or None


def detect_lang(text):
    t = text or ''
    if _JA_RE.search(t):
        return 'ja'
    if _KO_RE.search(t):
        return 'ko'
    if _CYR_RE.search(t):
        return 'ru'
    if _GREK_RE.search(t):
        return 'el'
    if _RE_LATIN_ANY.search(t):
        # 中文为主、只夹杂少量英文单词/缩写的句子仍按中文逐字注拼音（英文段不注拼音、仅占位），避免被误判为英文句而丢失拼音
        han_cnt = len(_KOMMA_RE.findall(t))
        en_words = len(_WORD_SPLIT.findall(t))
        if han_cnt >= 2 and han_cnt >= en_words:
            return 'zh'
        return _detect_latin_lang(t)
    if _KOMMA_RE.search(t):
        return 'zh'
    return ''


def _ja_kana_fallback(text):
    """日语读音词典不可用或覆盖不足时的纯假名罗马音兜底（绝不输出中文声调拼音）。"""
    parts = []
    buf = []
    has_kana = False

    def _flush():
        if buf:
            parts.append(_kana_run(''.join(buf)))
            buf.clear()

    for ch in text:
        if ch in _KANA_SET or ch in ('ー', '〜', '～'):
            buf.append(ch)
            has_kana = True
        else:
            _flush()
            if ch.isspace() or re.match(r'[A-Za-z0-9]', ch):
                parts.append(ch)
            elif ch in ',.!?;:':
                parts.append(ch)
            else:
                parts.append(' ')
    _flush()
    s = re.sub(r'\s+', ' ', ''.join(parts)).strip()
    s = re.sub(r'\s+([,.!?;:])', r'\1', s)
    if not has_kana or not re.search(r'[a-z]{2,}', s):
        return None
    return s


# 中文高频虚词：用于在日语歌里识别夹杂的纯中文句子，避免误转日文罗马音或中文拼音
_ZH_FUNC_CHARS = set('的了吗呢吧我你他她在是有和就都也不很还又这那们着过与及或因为所以')
# 现代日语不使用或极少单独使用的简体特征字/中文虚字（用于无假名纯汉字长句的语言判别）
_SIMP_ONLY_CHARS = set(
    '银钱门车话语音读听写国发后会过还们为么没无与从对让买卖书龙鸟鱼马牛羊鸡爱恨东西南北中'
    '广厂电风热云雨电丝红绿蓝黄白纸笔墨刀剑歌舞快乐伤悲苦酸甜咸辣'
)
_SIMP_STRICT_CHARS = set(
    '银钱门车话读听发还们为么买卖书龙鸟鱼鸡鸭爱广厂电风丝红绿蓝语汉让从对'
)


def _looks_like_zh_pure_cjk(s):
    """判断无假名的纯汉字句是否是中文句：只看中文虚词/固定词组与真简体特征字，绝不按 >=8 汉字一刀切。"""
    s = str(s or '')
    han = _KOMMA_RE.findall(s)
    n_han = len(han)
    if n_han < 2:
        return False
    if any(ch in _SIMP_STRICT_CHARS for ch in han):
        return True
    if re.search(
            r'[的吗呢吧啦嘛]|我们|你们|他们|她们|什么|没有|就是|因为|所以|这个|那个|可以|知道|喜欢|觉得|'
            r'如果|已经|不是|还是|但是|为什么|怎么|现在|今天|明天|真的|不要|不能|不会|一点|这样|那样', s):
        return True
    return False


def annotate(text):
    """返回 [phonetic, lang] 或 None"""
    t = str(text or '').strip()
    if not t or len(t) > 200:
        return None
    if is_credit_line(t):
        return None
    # 铁律：只要含日文假名（ひらがな/カタカナ），绝不允许走中文拼音，必须输出拉丁罗马音
    if _JA_RE.search(t):
        ph = _ja_phon(t)
        if not ph or re.search(r'[\u4e00-\u9fff]', ph):
            ph2 = _ja_kana_fallback(t)
            if ph2 and (not ph or len(re.findall(r'[a-z]{2,}', ph2)) >= len(re.findall(r'[a-z]{2,}', ph))):
                ph = ph2
        if not ph:
            ph = _ja_kana_fallback(t)
        if ph:
            ph = re.sub(r'\s+', ' ', ph).strip()
            if ph and ph.lower() != t.lower():
                return [ph, 'ja']
        return None
    lang = detect_lang(t)
    if not lang:
        return None
    ph = None
    if lang == 'ja':
        ph = _ja_phon(t)
    elif lang == 'ko':
        ph = _ko_phon(t)
    elif lang == 'en':
        ph = _en_phon(t) or _latin_phon(t, 'en')
    elif lang == 'ru':
        ph = _cyr_phon(t)
    elif lang == 'el':
        ph = _grek_phon(t)
    elif lang == 'zh':
        ph = _zh_pinyin(t)
    else:
        ph = _latin_phon(t, lang) or _en_phon(t)
    if lang == 'en' and _KOMMA_RE.search(t) and not re.search(r'[A-Za-z]{2,}', t.replace(' ', '')):
        return None
    if not ph:
        return None
    ph = re.sub(r'\s+', ' ', ph).strip()
    if not ph or ph.lower() == t.lower():
        return None
    return [ph, lang]


def annotate_lines(lines):
    """lines: [[t, text(, end)], ...] -> 与 lines 严格等长、逐行一一对应的列表，元素为 [phonetic, lang] 或 None。
    规则：
      - 信用行（作词/作曲/编曲等）对应位置恒为 None（保留数组长度，不删行，绝不造成下标错位）；
      - 任何含假名的行只输出日语罗马音（lang='ja'），绝不出带声调的中文拼音；
      - 日语歌（song_ja）里夹杂的纯汉字行按日语词典转罗马音，疑似中文句或读音不确定时给 None，绝不给中文拼音。
    """
    n_lines = len(lines) if isinstance(lines, (list, tuple)) else 0
    texts = []
    for i in range(n_lines):
        l = lines[i]
        try:
            if isinstance(l, dict):
                texts.append(str(l.get('text') or ''))
            else:
                texts.append(str(l[1]) if isinstance(l, (list, tuple)) and len(l) > 1 and l[1] is not None else '')
        except Exception:
            texts.append('')
    non_credit = [t for t in texts if t.strip() and not is_credit_line(t)]
    kana_flags = [bool(_JA_RE.search(t)) for t in texts]
    kana_cnt = sum(1 for t in non_credit if _JA_RE.search(t))
    n_nc = len(non_credit)
    song_ja = (kana_cnt >= 2 and kana_cnt >= max(1, int(n_nc * 0.12))) or (kana_cnt >= 1 and n_nc <= 6)
    out = []
    for idx, txt in enumerate(texts):
        st = txt.strip()
        if not st or is_credit_line(st):
            out.append(None)
            continue
        if _JA_RE.search(st):
            ent = annotate(st)
            if isinstance(ent, list) and len(ent) > 1 and ent[1] == 'zh':
                ent = None
            out.append(ent)
            continue
        if _KOMMA_RE.search(st):
            near_kana = any(kana_flags[j] for j in range(max(0, idx - 3), min(n_lines, idx + 4)) if j != idx)
            ctx_ja = bool(song_ja or near_kana)
            if ctx_ja and not _looks_like_zh_pure_cjk(st):
                ph = _ja_phon_full(st)
                if (ph and ph.lower() != st.lower() and re.search(r'[A-Za-z]{2,}', ph)
                        and not re.search(r'[\u4e00-\u9fff]', ph)):
                    out.append([ph, 'ja'])
                else:
                    out.append(None)
                continue
        out.append(annotate(st))
    if len(out) != n_lines:
        out = (out + [None] * n_lines)[:n_lines]
    return out
