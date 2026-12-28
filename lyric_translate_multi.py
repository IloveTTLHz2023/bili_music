# -*- coding: utf-8 -*-
"""W14-L 多翻译员 / 多语种歌词翻译 + 每首备案（纯离线可测，网络调用全部可 mock）。

支持目标语言：中文 / 英文 / 日文 / 韩文 / 俄文 / 西语 / 法语 / 德语 / 葡语 / 意语 / 越南语 / 印尼语 / 土耳其语 / 泰语 / 阿拉伯语。
翻译员优先级（zh）：网易云 tlyric（动态多候选搜索拼接）→ B站 AI 翻译字幕 → 机器翻译（Google gtx / MyMemory）
翻译员优先级（其它语种）：机器翻译（Google gtx / MyMemory）→ 以已有中文对照为枢轴再机翻 → 回退空
所有结果按 lines_hash 存 .trans_v1.json（ver=3，兼容 ver=2），并在歌词缓存里写 ml_record 备案：
原语言、注音语种、翻译歌词（分语种）与来源。
"""
from __future__ import annotations

import json
import os
import re
import time
import html as _html
import urllib.parse
import urllib.request

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36'

TARGET_LANGS = {
    'zh': {'name': '中文', 'google': 'zh-CN', 'my': 'zh-CN'},
    'en': {'name': 'English', 'google': 'en', 'my': 'en-GB'},
    'ja': {'name': '日本語', 'google': 'ja', 'my': 'ja-JP'},
    'ko': {'name': '한국어', 'google': 'ko', 'my': 'ko-KR'},
    'ru': {'name': 'Русский', 'google': 'ru', 'my': 'ru-RU'},
    'es': {'name': 'Español', 'google': 'es', 'my': 'es-ES'},
    'fr': {'name': 'Français', 'google': 'fr', 'my': 'fr-FR'},
    'de': {'name': 'Deutsch', 'google': 'de', 'my': 'de-DE'},
    'pt': {'name': 'Português', 'google': 'pt', 'my': 'pt-BR'},
    'it': {'name': 'Italiano', 'google': 'it', 'my': 'it-IT'},
    'vi': {'name': 'Tiếng Việt', 'google': 'vi', 'my': 'vi-VN'},
    'id': {'name': 'Bahasa Indonesia', 'google': 'id', 'my': 'id-ID'},
    'tr': {'name': 'Türkçe', 'google': 'tr', 'my': 'tr-TR'},
    'th': {'name': 'ไทย', 'google': 'th', 'my': 'th-TH'},
    'ar': {'name': 'العربية', 'google': 'ar', 'my': 'ar-SA'},
}

_LANG_ALIAS = {
    'zh-cn': 'zh', 'zh_cn': 'zh', 'cn': 'zh', 'chinese': 'zh', '中文': 'zh', 'chs': 'zh',
    'en-us': 'en', 'en-gb': 'en', 'english': 'en', '英文': 'en', '英语': 'en',
    'jp': 'ja', 'ja-jp': 'ja', 'japanese': 'ja', '日文': 'ja', '日语': 'ja',
    'kr': 'ko', 'ko-kr': 'ko', 'korean': 'ko', '韩文': 'ko', '韩语': 'ko',
    'ru-ru': 'ru', 'russian': 'ru', '俄文': 'ru', '俄语': 'ru',
    'es-es': 'es', 'sp': 'es', 'spanish': 'es', 'pt-br': 'pt', 'portuguese': 'pt',
    'fr-fr': 'fr', 'french': 'fr', 'de-de': 'de', 'german': 'de',
}


def normalize_lang(lang):
    s = str(lang or '').strip().lower().replace(' ', '')
    if not s or s in ('auto', 'origin', 'orig'):
        return 'zh'
    if s in TARGET_LANGS:
        return s
    if s in _LANG_ALIAS:
        return _LANG_ALIAS[s]
    for k in TARGET_LANGS:
        if s.startswith(k + '-') or s.startswith(k + '_'):
            return k
    return s if s in TARGET_LANGS else 'zh'


def available_langs():
    return [{'code': k, 'name': v['name']} for k, v in TARGET_LANGS.items()]


def _lyr():
    import lyrics as _l
    return _l


def _cache_path(key):
    return _lyr()._trans_cache_path(key)


def _read_trans_cache(key):
    try:
        p = _cache_path(key)
        if os.path.isfile(p):
            with open(p, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if isinstance(d, dict):
                return d
    except Exception:
        pass
    return {}


def _write_trans_cache(key, d):
    try:
        p = _cache_path(key)
        tmp = p + '.tmp.%d' % os.getpid()
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, p)
        return True
    except Exception:
        return False


def _http_get_text(url, timeout=6.0):
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'application/json,text/plain,*/*'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return raw.decode('utf-8', 'replace')


def _nonempty_ratio(arr):
    if not arr:
        return 0.0
    return sum(1 for x in arr if str(x or '').strip()) / float(len(arr))


def _clean_lines_texts(lines):
    out = []
    for x in (lines or []):
        try:
            out.append(str(x[1] if isinstance(x, (list, tuple)) and len(x) > 1 else (x.get('text') if isinstance(x, dict) else '')).strip())
        except Exception:
            out.append('')
    return out


def detect_orig_lang(lines):
    texts = _clean_lines_texts(lines)
    kana = sum(len(re.findall(r'[\u3040-\u30ff]', t)) for t in texts)
    hangul = sum(len(re.findall(r'[\uac00-\ud7a3]', t)) for t in texts)
    cyr = sum(len(re.findall(r'[\u0400-\u04ff]', t)) for t in texts)
    han = sum(len(re.findall(r'[\u4e00-\u9fff]', t)) for t in texts)
    lat = sum(len(re.findall(r'[A-Za-z\u00c0-\u024f]', t)) for t in texts)
    th = sum(len(re.findall(r'[\u0e00-\u0e7f]', t)) for t in texts)
    ar = sum(len(re.findall(r'[\u0600-\u06ff]', t)) for t in texts)
    if kana >= 4 or (kana >= 1 and kana >= han * 0.08):
        return 'ja'
    if hangul >= 2:
        return 'ko'
    if cyr >= 2:
        return 'ru'
    if th >= 2:
        return 'th'
    if ar >= 2:
        return 'ar'
    if han >= 2 and han >= lat:
        return 'zh'
    if lat >= 2:
        return 'en'
    return 'zh' if han else ''


def _merge_trans(parts, n):
    out = [''] * n
    srcs = []
    for arr, label in parts:
        if not arr or len(arr) != n:
            continue
        used = 0
        for i in range(n):
            if not str(out[i] or '').strip() and str(arr[i] or '').strip():
                out[i] = str(arr[i]).strip()
                used += 1
        if used:
            srcs.append(label)
    return out, ' + '.join(srcs)


# ----------------------------------------------------------------------------
# 机器翻译员（Google gtx / MyMemory）—— 批量按行拼接，保证行数严格一致
# ----------------------------------------------------------------------------
def _split_batches(texts, max_chars=1200, max_lines=40):
    batches, cur, ln = [], [], 0
    for i, t in enumerate(texts):
        s = str(t or '')
        if cur and (ln + len(s) + 1 > max_chars or len(cur) >= max_lines):
            batches.append((cur, i - len(cur)))
            cur, ln = [], 0
        cur.append(s)
        ln += len(s) + 1
    if cur:
        batches.append((cur, len(texts) - len(cur)))
    return batches


def _parse_google_json(txt):
    j = json.loads(txt)
    parts = []
    if isinstance(j, list) and j and isinstance(j[0], list):
        for seg in j[0]:
            if isinstance(seg, list) and seg and seg[0] is not None:
                parts.append(str(seg[0]))
    return ''.join(parts)


def _google_translate(lines, target, sl='auto'):
    texts = _clean_lines_texts(lines)
    n = len(texts)
    if not n:
        return None
    out = [''] * n
    code = TARGET_LANGS.get(target, {}).get('google') or target
    for batch, start in _split_batches(texts):
        q = '\n'.join(batch)
        url = 'https://translate.googleapis.com/translate_a/single?client=gtx&sl=%s&tl=%s&dt=t&q=%s' % (
            urllib.parse.quote(sl), urllib.parse.quote(code), urllib.parse.quote(q))
        try:
            raw = _http_get_text(url, timeout=7.0)
            got = _parse_google_json(raw)
        except Exception:
            return None
        rows = str(got).split('\n')
        if len(rows) == len(batch):
            for k, r in enumerate(rows):
                out[start + k] = r.strip()
        elif len(batch) == 1:
            out[start] = str(got).strip()
        else:
            # 行数漂移：退化为逐行请求（仍失败则本次失败）
            for k, line in enumerate(batch):
                if not line.strip():
                    continue
                u1 = 'https://translate.googleapis.com/translate_a/single?client=gtx&sl=%s&tl=%s&dt=t&q=%s' % (
                    urllib.parse.quote(sl), urllib.parse.quote(code), urllib.parse.quote(line))
                try:
                    out[start + k] = _parse_google_json(_http_get_text(u1, timeout=5.0)).strip()
                except Exception:
                    return None
    return out


def _mymemory_translate(lines, target, sl='autodetect'):
    texts = _clean_lines_texts(lines)
    n = len(texts)
    if not n:
        return None
    out = [''] * n
    pair_code = TARGET_LANGS.get(target, {}).get('my') or target
    for batch, start in _split_batches(texts, max_chars=420, max_lines=20):
        q = '\n'.join(batch)
        ok_batch = False
        for src_code in (sl, 'en'):
            url = 'https://api.mymemory.translated.net/get?q=%s&langpair=%s|%s' % (
                urllib.parse.quote(q), urllib.parse.quote(src_code), urllib.parse.quote(pair_code))
            try:
                j = json.loads(_http_get_text(url, timeout=7.0))
                got = ((j.get('responseData') or {}).get('translatedText')) or ''
                got = _html.unescape(str(got))
            except Exception:
                continue
            if not got:
                continue
            rows = got.split('\n')
            if len(rows) == len(batch):
                for k, r in enumerate(rows):
                    out[start + k] = r.strip()
                ok_batch = True
                break
            if len(batch) == 1:
                out[start] = got.strip()
                ok_batch = True
                break
        if not ok_batch and any(x.strip() for x in batch):
            return None
    return out


def translate_lines_machine(lines, target, providers=('google', 'mymemory')):
    """多机器翻译员按顺序尝试并逐行拼接，返回 (trans_list, src_label)。"""
    n = len(lines or [])
    parts = []
    for p in providers:
        try:
            arr = _mymemory_translate(lines, target) if p == 'mymemory' else _google_translate(lines, target)
        except Exception:
            arr = None
        if arr and len(arr) == n and any(str(x or '').strip() for x in arr):
            parts.append((arr, '机翻·Google' if p == 'google' else '机翻·MyMemory'))
            if _nonempty_ratio(arr) >= 0.98:
                break
    return _merge_trans(parts, n)


# ----------------------------------------------------------------------------
# 网易云 tlyric 动态搜索（多个候选 song_id 逐个取翻译并映射到当前 lines，择优拼接）
# ----------------------------------------------------------------------------
def _netease_candidates(item, cur, key, max_songs=8):
    L = _lyr()
    sids = []
    try:
        sid0 = L._find_netease_song_id_for(item, cur or {}, key)
    except Exception:
        sid0 = None
    if sid0:
        sids.append(str(sid0))
    try:
        if (cur or {}).get('song_id'):
            sids.insert(0, str(cur.get('song_id')))
    except Exception:
        pass
    queries = []
    try:
        m_txt = str((cur or {}).get('match') or '')
        t0 = m_txt.split(' - ')[0].strip() if ' - ' in m_txt else ''
        if t0 and t0.lower() not in ('asr', 'faster-whisper'):
            queries.append(t0)
        for q in ((cur or {}).get('queries') or [])[:3]:
            if q and q not in queries:
                queries.append(q)
    except Exception:
        pass
    if not queries:
        try:
            queries = [x for x in L._queries_for(item or {}, '')[:3] if x]
        except Exception:
            queries = []
    for q in queries[:3]:
        try:
            songs = L.ne_search(q, limit=8, stype=1) or []
        except Exception:
            songs = []
        for rk, s in enumerate(songs[:5]):
            sid = (s or {}).get('id')
            if sid and str(sid) not in sids:
                sids.append(str(sid))
            if len(sids) >= max_songs:
                break
        if len(sids) >= max_songs:
            break
    return sids[:max_songs]


def _is_multi_song_mix(item, cur):
    for d in (cur or {}, item or {}):
        if not isinstance(d, dict):
            continue
        src = str(d.get('source') or '')
        if d.get('long_mix') or d.get('mashup') or src in ('long_mix', 'mashup'):
            return True
    return False


def _donor_line_matches(L, lines, lrc_lines):
    """候选 donor 原 LRC 与当前 lines 的单调文本匹配：返回 (文本命中率, 每行对应 donor 行号, 清洗后 LRC)。
    纯离线文本比较；只把文本对得上的行号交给译文映射，不做跨源盲时间铺底。"""
    try:
        clean_lrc = L._clean_lrc_verbatim(lrc_lines or [])
    except Exception:
        clean_lrc = []
    if not clean_lrc or not lines:
        return 0.0, [-1] * len(lines or []), clean_lrc
    norm_lrc = [L._ja_norm_txt(x[1]) for x in clean_lrc]
    ptr = 0
    matched = 0
    n_cur = 0
    line_to_lrc = []
    for x in lines:
        txt = x[1] if isinstance(x, (list, tuple)) and len(x) > 1 else (x.get('text') if isinstance(x, dict) else '')
        nx = L._ja_norm_txt(txt)
        if not nx:
            line_to_lrc.append(-1)
            continue
        n_cur += 1
        hi_j = min(len(clean_lrc), ptr + 30)
        found = -1
        for j in range(ptr, hi_j):
            if nx and nx == norm_lrc[j]:
                found = j
                break
        if found < 0:
            best_j, best_s = -1, 0.0
            for j in range(ptr, hi_j):
                s = L._ja_sim(txt, clean_lrc[j][1])
                if s > best_s:
                    best_s, best_j = s, j
            if best_j >= 0 and best_s >= 0.80:
                found = best_j
        line_to_lrc.append(found)
        if found >= 0:
            matched += 1
            ptr = found + 1
    return (matched / float(n_cur or 1)), line_to_lrc, clean_lrc


def netease_tlyric_dynamic(item, cur, lines, key, target='zh'):
    """动态搜索多首候选的网易云 tlyric：要求 donor 原词与当前 lines 文本相似度达标，且只贴到文本匹配行。"""
    if target != 'zh':
        return None, '', {}
    try:
        # 多段长混剪/混剪禁止拿单一整轨 LRC 的 tlyric 硬套全片（交由 B站 AI 翻译/机翻兜底）
        if _is_multi_song_mix(item, cur):
            return None, '', {}
        L = _lyr()
        n = len(lines or [])
        if not n:
            return None, '', {}
        best = None
        best_meta = {}
        for sid in _netease_candidates(item, cur, key):
            try:
                tr_raw = L.ne_lyric_tr(sid)
                tr_lines = L._clean_tr_lines(tr_raw) if tr_raw else []
                if not tr_lines:
                    continue
                orig_raw = L.ne_lyric(sid)
                lrc_lines = L.parse_lrc(orig_raw) if orig_raw else []
                sim_ratio, line_to_lrc, clean_lrc = _donor_line_matches(L, lines, lrc_lines)
                if sim_ratio < 0.35:
                    continue
                lrc_trans = L._map_tr_by_window(clean_lrc, tr_lines)
                mapped = [''] * n
                for i, li in enumerate(line_to_lrc):
                    if 0 <= li < len(lrc_trans):
                        mapped[i] = str(lrc_trans[li] or '').strip()
                ratio = _nonempty_ratio(mapped)
                if ratio <= 0:
                    continue
                score = ratio * 60.0 + sim_ratio * 40.0 + min(len(tr_lines), 80) * 0.15
                if best is None or score > best[0]:
                    best = (score, mapped)
                    cand_title = str((clean_lrc[0][1] if clean_lrc else '') or '')[:40]
                    best_meta = {'song_id': sid, 'ratio': round(ratio, 2), 'sim': round(sim_ratio, 3), 'match': cand_title}
            except Exception:
                continue
        if best:
            return best[1], '网易云翻译', best_meta
    except Exception:
        return None, '', {}
    return None, '', {}


def bilibili_translate(item, lines):
    """B站 AI 翻译字幕轨：每行译文只归属重叠最大的那一行原词。"""
    L = _lyr()
    n = len(lines or [])
    if not n:
        return None, ''
    try:
        sub = L._fetch_bili_subtitle(item, 'translate')
    except Exception:
        sub = None
    sl = (sub or {}).get('lines') or []
    if not sl or not sub or not (sub.get('ai_type') == 1 or sub.get('lan')):
        return None, ''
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
    assigned = [[] for _ in range(n)]
    for t0, t1, tx in tr_items:
        best_i, best_ov = -1, 0.2
        for i, x in enumerate(lines):
            try:
                l0 = float(x[0])
                raw_end = float(x[2]) if len(x) > 2 and x[2] else 0.0
                next_l = float(lines[i + 1][0]) if i + 1 < n else l0 + 4.5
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
    out = [''] * n
    for i in range(n):
        if assigned[i]:
            assigned[i].sort(key=lambda z: z[0])
            out[i] = ' '.join(x[1] for x in assigned[i]).strip()
    if any(x.strip() for x in out):
        return out, 'B站 AI 翻译'
    return None, ''


# ----------------------------------------------------------------------------
# 备案：写入歌词缓存 ml_record（注音/原语言/翻译歌词/来源）
# ----------------------------------------------------------------------------
def _record_in_lyric_cache(key, item, cur, lines, lang, trans, src, langs_map=None):
    try:
        L = _lyr()
        base = L._read_cache(key) if key else None
        if not isinstance(base, dict) or not base.get('lines'):
            return False
        if L._lines_text_hash(base.get('lines') or []) != L._lines_text_hash(lines or []):
            # 当前缓存 lines 已变化：只记录与当前缓存一致时的翻译
            return False
        ph = base.get('phonetics') or []
        phon_langs = sorted(set(str(x[1]) for x in ph if isinstance(x, (list, tuple)) and len(x) > 1 and x[1]))
        rec = dict(base.get('ml_record') or {})
        rec['orig_lang'] = detect_orig_lang(base.get('lines') or [])
        rec['phonetics_langs'] = phon_langs
        rec['phon_ver'] = base.get('phon_ver')
        rec['phonetic_lines'] = sum(1 for x in ph if x)
        trans_map = dict(rec.get('translations') or {})
        if langs_map:
            for lg, ent in langs_map.items():
                if isinstance(ent, dict) and ent.get('trans'):
                    trans_map[lg] = {'src': ent.get('src') or '', 'trans': list(ent.get('trans') or []),
                                     'ts': ent.get('ts') or time.time()}
        if trans is not None:
            trans_map[lang] = {'src': src or '', 'trans': list(trans), 'ts': time.time()}
        rec['translations'] = trans_map
        rec['updated'] = time.time()
        base['ml_record'] = rec
        # 根字段保持中文对照兼容：trans / trans_src / trans_lang
        if lang == 'zh' and trans is not None:
            base['trans'] = list(trans)
            base['trans_src'] = src or ''
            base['trans_lang'] = 'zh'
        L._write_cache(key, base)
        return True
    except Exception:
        return False


# ----------------------------------------------------------------------------
# 主入口：取/生成某语种翻译（缓存命中 0 网络）
# ----------------------------------------------------------------------------
def get_or_translate(item, key, cur, lines, lang='zh', force=False):
    lang = normalize_lang(lang)
    if lang not in TARGET_LANGS:
        return {'ok': False, 'error': '暂不支持的目标语种：' + str(lang), 'trans': [], 'src': '', 'lang': lang}
    L = _lyr()
    n = len(lines or [])
    if not n:
        return {'ok': True, 'trans': [], 'src': '', 'lang': lang, 'cached': False}
    lh = L._lines_text_hash(lines)
    d = _read_trans_cache(key)
    # ver2 旧缓存迁移为 zh
    langs_map = {}
    if isinstance(d, dict) and d.get('ver') in (2, 3) and d.get('lines_hash') == lh:
        if d.get('ver') == 2 and isinstance(d.get('trans'), list) and len(d['trans']) == n:
            langs_map['zh'] = {'trans': d.get('trans'), 'src': d.get('src') or '', 'ts': d.get('ts') or 0}
        if isinstance(d.get('langs'), dict):
            for k, v in d['langs'].items():
                if isinstance(v, dict) and isinstance(v.get('trans'), list) and len(v['trans']) == n:
                    langs_map[k] = v
    hit = langs_map.get(lang)
    if (isinstance(hit, dict) and lang == 'zh' and str(hit.get('src') or '').startswith('网易云翻译')
            and _is_multi_song_mix(item, cur)):
        hit = None
    if isinstance(hit, dict) and isinstance(hit.get('trans'), list) and len(hit['trans']) == n and any(str(x or '').strip() for x in hit['trans']) and not force:
        _record_in_lyric_cache(key, item, cur, lines, lang, None, '', langs_map)
        return {'ok': True, 'trans': list(hit['trans']), 'src': hit.get('src') or '', 'lang': lang,
                'src_lang': detect_orig_lang(lines), 'cached': True, 'langs': available_langs()}

    orig_lang = detect_orig_lang(lines)
    providers_used = []
    if lang == 'zh':
        try:
            tr_ne, src_ne, meta_ne = netease_tlyric_dynamic(item, cur, lines, key, 'zh')
        except Exception:
            tr_ne, src_ne, meta_ne = None, '', {}
        if tr_ne:
            providers_used.append((tr_ne, src_ne + (('·' + str(meta_ne.get('match') or '')) if meta_ne.get('match') else '')))
        if not providers_used or _nonempty_ratio(providers_used[0][0]) < 0.85:
            tr_b, src_b = bilibili_translate(item, lines)
            if tr_b:
                providers_used.append((tr_b, src_b))
        # 原词本身是中文：无需机翻；外语且官方翻译缺失时用机器翻译员补齐
        if orig_lang != 'zh' and (not providers_used or _nonempty_ratio(providers_used[0][0]) < 0.98):
            tr_m, src_m = translate_lines_machine(lines, 'zh')
            if tr_m and any(x.strip() for x in tr_m):
                providers_used.append((tr_m, src_m or '机翻'))
        trans, src_lbl = _merge_trans(providers_used, n)
        if not any(x.strip() for x in trans) and orig_lang == 'zh':
            src_lbl = '原文即中文'
    else:
        tr_m, src_m = translate_lines_machine(lines, lang)
        if tr_m and any(x.strip() for x in tr_m):
            providers_used.append((tr_m, src_m or '机翻'))
        # 枢轴：先取中文对照，若机翻直译覆盖不足则中文→目标语种再拼一遍
        if _nonempty_ratio(tr_m or []) < 0.9:
            zh_hit = langs_map.get('zh') or {}
            zh_lines = zh_hit.get('trans')
            if not isinstance(zh_lines, list) or len(zh_lines) != n or not any(str(x or '').strip() for x in zh_lines):
                zh_res = get_or_translate(item, key, cur, lines, 'zh', force=False)
                zh_lines = zh_res.get('trans') if isinstance(zh_res, dict) else None
                if zh_res.get('trans'):
                    langs_map['zh'] = {'trans': zh_lines, 'src': zh_res.get('src') or '', 'ts': time.time()}
            if isinstance(zh_lines, list) and len(zh_lines) == n and any(str(x or '').strip() for x in zh_lines):
                tr_p, src_p = translate_lines_machine([[0, str(x or '')] for x in zh_lines], lang)
                if tr_p and any(x.strip() for x in tr_p):
                    providers_used.append((tr_p, (src_p or '机翻') + '（中文枢轴）'))
        trans, src_lbl = _merge_trans(providers_used, n)

    if not isinstance(trans, list) or len(trans) != n:
        trans = [''] * n
    langs_map[lang] = {'trans': list(trans), 'src': src_lbl or '', 'ts': time.time()}
    d = d if isinstance(d, dict) else {}
    d.update({'ver': 3, 'lines_hash': lh, 'ts': time.time(), 'langs': langs_map,
              'src_lang': orig_lang, 'providers': src_lbl or ''})
    if lang == 'zh':
        d['trans'] = list(trans)
        d['src'] = src_lbl or ''
    elif not isinstance(d.get('trans'), list) or len(d.get('trans')) != n:
        zh0 = (langs_map.get('zh') or {}).get('trans')
        if isinstance(zh0, list) and len(zh0) == n:
            d['trans'] = list(zh0)
            d['src'] = (langs_map.get('zh') or {}).get('src') or ''
    _write_trans_cache(key, d)
    _record_in_lyric_cache(key, item, cur, lines, lang, trans, src_lbl, langs_map)
    return {'ok': True, 'trans': list(trans), 'src': src_lbl or '', 'lang': lang,
            'src_lang': orig_lang, 'cached': False, 'langs': available_langs()}


def translate_lines_fallback(lines, target='zh'):
    """给旧 zh 翻译流程兜底：仅机器翻译，失败返回 ([], '')。"""
    tr, src = translate_lines_machine(lines, normalize_lang(target))
    return tr or ['' ] * len(lines or []), src or ''
