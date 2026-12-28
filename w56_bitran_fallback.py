# -*- coding: utf-8 -*-
"""W56 · B站 AI 翻译轨轻量兜底（不做整段回译；对齐 CONTRACT.md §3/§5）。

1. 复用生产 `lyrics._fetch_bili_subtitle(item, 'translate')` 与 `lyrics._bitran_real_lines` / `bitran` 约定，
   不新增抓取通道；只做「分类 → 中文译文兜底/双语附加 / 外语译文仅作检索线索 → 时间重叠映射 → provenance 标注」。
2. 中文译文轨 → 直接作为中文译文兜底（`source='bitran'`、`translate_fallback=True`、`source_priority='fallback_translation'`、
   机器翻译 `machine_translated=True`、confidence 永远低于原词），或对有原词的结果附加双语 `trans`（不改 `lines`/来源/优先级）。
3. 外语译文轨 → 只当轻量搜索线索：歌名/译名/关键句/关键词（可选经 Capability Router 由 2B 产 2–3 个原语言检索词，只产检索词不产歌词）；
   命中多源原词后按时间重叠映射为双语 `trans` 并标来源；不命中则保留译文低置信兜底。
4. 缓存：LYRIC_CACHE_VER='w56-lyr-1'；cache_key = sha1(BV|CID + title_hash + model_id + quant + LYRIC_CACHE_VER)[:16]；
   结果内嵌 `w56={cache_ver,cache_key,provenance}`；旧（无 w56 provenance/时间戳）的 bitran 缓存仅在标志关闭/原管线可用，
   开启 W56 时译文兜底缓存不被当成「健康原词」永久锁死（TTL 内复用、过期重试原词；L3 只读）。
5. 写入保护：译文兜底永不覆盖更高优先级原词缓存（官方 LRC / B站原声字幕 / ASR 原声 / 手动锁定）。
6. 所有函数在缺失 lyrics 模块/无网络/异常时安全降级（返回 ok=False + reason），不抛异常。

本模块只依赖标准库与 w56_router_adapter（可选）；对 `lyrics` 的引用全部是运行时安全调用，便于离线单测注入。
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from typing import Any, Dict, List, Optional, Sequence

MODULE_VERSION = "w56.0"
#: 契约 §3：歌词缓存版本（W56 命名空间；主歌词缓存仍兼容生产 v20，本模块的新侧车/兜底 provenance 用此版本）
LYRIC_CACHE_VER = "w56-lyr-1"
W56_CACHE_VER = LYRIC_CACHE_VER

#: 译文兜底缓存多久后允许重新尝试更高优先级原词源（秒；BM_W56_BITRAN_RECHECK_TTL 可覆盖）
BITRAN_RECHECK_TTL_S = 6 * 3600.0

FALLBACK_PRIORITY_TAG = "fallback_translation"
CLUE_ORIG_PRIORITY_TAG = "clue_matched_original"

_PLACEHOLDER_RE = re.compile(
    r"(?i)^(?:m[úu]sica|music|音乐|歌曲|伴奏|instrumental|inst\.?|♪+|♫+|…+|\.{2,}|-+|\[音乐\]|\(音乐\)|纯音乐|配乐)$")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]")
_WORD_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]{3,}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]{2,}")

#: 轻量多语种停用词（只用于从译文里提关键词，避免把 "estoy/the/and" 当检索词）
_STOPWORDS = {
    # es
    "estoy", "esta", "este", "esto", "estas", "estos", "estamos", "están", "estan", "para", "como", "pero",
    "todo", "todos", "toda", "todas", "nada", "solo", "sólo", "cuando", "porque", "por", "con", "sin", "que",
    "los", "las", "del", "una", "uno", "unos", "unas", "mis", "tus", "sus", "nuestro", "nuestra", "muy", "más",
    "mas", "también", "tambien", "hay", "fue", "era", "ser", "soy", "eres", "somos", "tiene", "tengo", "hacer",
    "hace", "hacia", "desde", "hasta", "entre", "sobre", "bajo", "otra", "otro", "otros", "otras", "aquí",
    "aqui", "allí", "alli", "ahora", "siempre", "nunca", "puede", "puedo", "quiero", "quieres", "siento",
    # en
    "the", "and", "that", "with", "this", "have", "from", "your", "you", "are", "was", "were", "for", "not",
    "but", "all", "can", "her", "his", "she", "him", "they", "them", "their", "there", "then", "than", "when",
    "what", "who", "will", "would", "could", "should", "been", "being", "into", "over", "just", "like", "know",
    "don", "got", "get", "out", "too", "very", "about", "because", "where", "how", "why", "its", "it's",
    "i'm", "i've", "i'll", "don't", "can't", "won't", "let", "lets", "let's",
    # fr / de / pt 常见
    "les", "des", "une", "pour", "avec", "dans", "pas", "que", "qui", "sur", "mais", "plus", "tout", "comme",
    "der", "die", "das", "und", "ist", "ich", "nicht", "ein", "eine", "mit", "auf", "für", "fur", "von", "zu",
    "dem", "den", "sich", "auch", "wie", "wir", "sie", "es", "não", "nao", "uma", "como", "mais", "mas",
}


# ---------------------------------------------------------------------------
# 契约 §3：cache_key / provenance（LYRIC_CACHE_VER='w56-lyr-1'）
# ---------------------------------------------------------------------------

def _identity_of(item: Any) -> str:
    """BV|CID（无 CID 时用 BV；无 BV 时退回 key）。"""
    it = item if isinstance(item, dict) else {}
    bv = str(it.get("bvid") or it.get("key") or "").strip()
    cid = str(it.get("cid") or "").strip()
    if not bv:
        key = str(it.get("key") or "").strip()
        if "#" in key:
            bv, _, rest = key.partition("#")
            cid = cid or rest
        else:
            bv = key
    if cid and cid != "0":
        return "%s|%s" % (bv, cid)
    return bv


def title_hash_of(item: Any) -> str:
    it = item if isinstance(item, dict) else {}
    t = str(it.get("title") or "").strip()
    return hashlib.sha1(t.encode("utf-8")).hexdigest()[:16]


def cache_key_of(item: Any, model_id: str = "", quant: str = "") -> str:
    """契约 cache_key = sha1(BV|CID + title_hash + model_id + quant + LYRIC_CACHE_VER)[:16]。"""
    raw = "%s|%s|%s|%s|%s" % (_identity_of(item), title_hash_of(item), str(model_id or ""),
                              str(quant or ""), LYRIC_CACHE_VER)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def bitran_cache_key(item: Any, model_id: str = "bitran", quant: str = "translate") -> str:
    """翻译轨兜底/线索结果的命名空间 cache_key（model_id=bitran / quant=translate）。"""
    return cache_key_of(item, model_id=model_id or "bitran", quant=quant or "translate")


def quant_of_provider(provider_id: str) -> str:
    """按 provider_id 推断量化标记（仅用于 cache_key 命名空间，不做选型）。"""
    p = str(provider_id or "").lower()
    if not p:
        return ""
    if p.startswith("online_") or p in ("local_qwen4_35b",):
        return "remote"
    return "Q4_K_M"


def build_provenance(kind: str, source: str = "bitran", item: Any = None, model_id: str = "bitran",
                     quant: str = "translate", route: Any = None, level: Any = None, confidence: Any = None,
                     machine_translated: bool = True, is_original: bool = False, note: str = "",
                     extra: Any = None) -> Dict[str, Any]:
    """构造结果 provenance（程序/模型/翻译轨来源、是否机器翻译、路由模型、缓存版本/key）。"""
    prov: Dict[str, Any] = {
        "ver": LYRIC_CACHE_VER,
        "kind": str(kind or ""),
        "source": str(source or ""),
        "model_id": str(model_id or ""),
        "quant": str(quant or ""),
        "cache_key": cache_key_of(item or {}, model_id=model_id, quant=quant),
        "machine_translated": bool(machine_translated),
        "is_original": bool(is_original),
        "level": (str(level) if level not in (None, "") else None),
        "generated_at": round(time.time(), 3),
        "note": str(note or ""),
    }
    try:
        prov["confidence"] = round(float(confidence), 2) if confidence is not None else None
    except Exception:
        prov["confidence"] = None
    if isinstance(route, dict) and route:
        prov["route"] = {
            "provider_id": str(route.get("provider_id") or ""), "tier": route.get("tier"),
            "source": str(route.get("source") or ""), "placeholder": bool(route.get("placeholder")),
            "reason": str(route.get("reason") or "")[:160], "budget": str(route.get("budget") or ""),
        }
    if isinstance(extra, dict):
        prov.update(extra)
    return prov


def _conf_label(c: float) -> str:
    try:
        c = float(c)
    except Exception:
        c = 0.0
    if c >= 0.78:
        return "high"
    if c >= 0.55:
        return "medium"
    if c >= 0.35:
        return "low"
    return "very_low"


def _is_num(v: Any) -> bool:
    try:
        f = float(v)
        return f == f and f not in (float("inf"), float("-inf"))
    except Exception:
        return False


def _real_lines(lines: Any, lyr: Any = None) -> List[List[Any]]:
    """剔除占位行并规范化为 [[t0, text, t1|None], ...]；优先复用 lyrics._bitran_real_lines。"""
    arr = None
    if lyr is not None and hasattr(lyr, "_bitran_real_lines"):
        try:
            arr = lyr._bitran_real_lines(lines)
        except Exception:
            arr = None
    if arr is None:
        arr = []
        for x in (lines or []):
            if isinstance(x, (list, tuple)) and len(x) >= 2:
                t = str(x[1] or "").strip()
                if t and not _PLACEHOLDER_RE.match(t):
                    arr.append(x)
    out: List[List[Any]] = []
    for x in arr or []:
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        try:
            t0 = round(float(x[0]), 2)
        except Exception:
            continue
        tx = str(x[1] or "").strip()
        if not tx or _PLACEHOLDER_RE.match(tx):
            continue
        t1 = None
        if len(x) > 2 and x[2] not in (None, ""):
            try:
                t1 = round(float(x[2]), 2)
            except Exception:
                t1 = None
        out.append([t0, tx, t1])
    out.sort(key=lambda z: z[0])
    return out


def _norm_sub(sub: Any, lyr: Any = None) -> Optional[Dict[str, Any]]:
    if not isinstance(sub, dict):
        return None
    raw = sub.get("lines") or []
    lines = _real_lines(raw, lyr)
    return {
        "lan": str(sub.get("lan") or ""),
        "lan_doc": str(sub.get("lan_doc") or ""),
        "ai_type": sub.get("ai_type"),
        "loose": bool(sub.get("loose")),
        "lines": lines,
        "raw_count": len(raw),
    }


def _guess_orig_lang(item: Dict[str, Any], lyr: Any = None) -> str:
    item = item or {}
    if lyr is not None:
        try:
            for x in (lyr._item_langs(item) or []):
                if x:
                    return str(x)
        except Exception:
            pass
        try:
            lg = lyr._lang_of_text(str(item.get("title") or ""))
            if lg:
                return str(lg)
        except Exception:
            pass
    title = str(item.get("title") or "")
    if _KANA_RE.search(title):
        return "ja"
    if _HAN_RE.search(title):
        return "zh"
    if _LATIN_RE.search(title):
        return "en"
    return ""


def classify_translate_track(item: Dict[str, Any], sub: Any, lyrics_mod: Any = None) -> Dict[str, Any]:
    """分类翻译轨：zh_fallback（中文译文可直接兜底/对照）/ foreign_clue（外语译文只做检索线索）/ too_thin 等。

    返回的 confidence 只表示「该翻译轨作为兜底/线索的可用置信」，永远低于原唱原词；不会标 high。
    """
    subn = _norm_sub(sub, lyrics_mod)
    if not subn:
        return {"kind": "none", "usable": False, "usable_fallback": False, "usable_clue": False,
                "confidence": 0.0, "confidence_label": "none",
                "reason": "无平台 AI 翻译轨（该视频没有 ai_type=1 字幕）"}
    lines = subn["lines"]
    n = len(lines)
    txt = " ".join(str(x[1]) for x in lines)
    chars = sum(len(re.sub(r"\s+", "", str(x[1] or ""))) for x in lines)
    han = len(_HAN_RE.findall(txt))
    kana = len(_KANA_RE.findall(txt))
    latin = len(_LATIN_RE.findall(txt))
    if n < 4 or chars < 24:
        return {"kind": "too_thin", "usable": False, "usable_fallback": False, "usable_clue": False,
                "confidence": 0.0, "confidence_label": "none",
                "line_count": n, "raw_count": subn["raw_count"], "chars": chars,
                "lan": subn["lan"], "lan_doc": subn["lan_doc"],
                "reason": "翻译轨有效行/字数过少（%d 行 / %d 字），不采用（防机翻碎轨）" % (n, chars)}

    if kana >= 4 and kana >= max(4, han * 0.35):
        text_lang = "ja"
    elif han >= 8 and han >= max(8, latin * 0.8):
        text_lang = "zh"
    elif latin >= 6:
        text_lang = "latin"
    elif han >= 4:
        text_lang = "zh"
    else:
        text_lang = "other"

    lan = str(subn.get("lan") or "").strip().lower()
    lan_doc_raw = str(subn.get("lan_doc") or "").strip()
    lan_doc = lan_doc_raw.lower()
    target_base = lan.replace("ai-", "").split("-")[0] if lan else ""
    if not target_base:
        if ("中文" in lan_doc_raw) or ("chinese" in lan_doc) or ("zh" in lan_doc):
            target_base = "zh"
        elif ("英文" in lan_doc_raw) or ("english" in lan_doc):
            target_base = "en"
        elif ("日" in lan_doc_raw) or ("japanese" in lan_doc):
            target_base = "ja"
    orig_guess = _guess_orig_lang(item or {}, lyrics_mod)

    is_zh_content = (text_lang == "zh")
    is_zh_target = (target_base == "zh") or (not target_base and is_zh_content)
    if is_zh_content or (is_zh_target and text_lang in ("zh", "other")):
        kind = "zh_fallback"
        usable_fallback = bool(n >= 8 and chars >= 60)
        usable_clue = False
        base_conf = 0.58 if usable_fallback else 0.45
        if orig_guess in ("ja", "en", "ko", "ru", "es", "fr", "de"):
            base_conf += 0.02          # 明确是外语原唱 → 中文轨确实是译文，兜底置信略高
        elif orig_guess in ("zh", ""):
            base_conf -= 0.03
        if target_base == "zh":
            base_conf += 0.02
        conf = round(max(0.30, min(0.64, base_conf)), 2)
        reason = "翻译轨为中文内容：可作中文兜底/双语对照来源（机翻译文，非原唱原词）"
    else:
        kind = "foreign_clue"
        usable_fallback = bool(n >= 8 and chars >= 60)
        usable_clue = True
        conf = 0.42
        reason = "译文为非中文/非原唱语言：只作轻量搜索线索（关键句/关键词/2B 检索词），不直接当原词"

    return {
        "kind": kind,
        "usable": bool(usable_fallback or usable_clue),
        "usable_fallback": usable_fallback,
        "usable_clue": usable_clue,
        "translate_lang": text_lang,
        "target_lang": target_base or text_lang,
        "orig_lang_guess": orig_guess,
        "lan": subn["lan"],
        "lan_doc": lan_doc_raw,
        "line_count": n,
        "raw_count": subn["raw_count"],
        "chars": chars,
        "han": han,
        "kana": kana,
        "latin": latin,
        "confidence": conf,
        "confidence_label": _conf_label(conf),
        "fallback_confidence": (conf if kind == "zh_fallback" else 0.32),
        "is_translation": bool(kind == "zh_fallback" and orig_guess and orig_guess != "zh"),
        "reason": reason,
    }


def build_search_clues(item: Dict[str, Any], sub: Any, meta: Optional[Dict[str, Any]] = None,
                       max_queries: int = 4, max_keywords: int = 5, lyrics_mod: Any = None) -> Dict[str, Any]:
    """从外语译文轨提取轻量搜索线索（歌名/译名/关键句/关键词），最多 max_queries 个查询词，避免大量联网。"""
    subn = _norm_sub(sub, lyrics_mod)
    meta = meta or {}
    out: Dict[str, Any] = {
        "queries": [], "title_queries": [], "key_sentences": [], "keywords": [], "snippet_queries": [],
        "source": "bitran_translate", "translate_lang": meta.get("translate_lang") or "",
        "orig_lang_guess": meta.get("orig_lang_guess") or "", "llm_terms": [], "llm_used": False,
    }
    if not subn or not subn["lines"]:
        return out
    lines = subn["lines"]

    title_queries: List[str] = []
    if lyrics_mod is not None:
        try:
            for q in (lyrics_mod._queries_for(item or {}, "") or []):
                s = str(q or "").strip()
                if s and s not in title_queries:
                    title_queries.append(s)
        except Exception:
            pass
    if not title_queries:
        t = str((item or {}).get("title") or "").strip()
        if t:
            title_queries.append(t)
    title_queries = title_queries[:2]

    # 关键句：优先反复出现、长度适中、信息量大的句子（跳过占位行/单字噪声）
    freq: Dict[str, int] = {}
    order: List[str] = []
    for x in lines:
        tx = re.sub(r"\s+", " ", str(x[1] or "")).strip()
        if len(tx) < 4:
            continue
        k = tx.lower()
        if k not in freq:
            order.append(tx)
        freq[k] = freq.get(k, 0) + 1
    cand_sents = []
    for tx in order:
        ln = len(tx)
        if not (4 <= ln <= 80):
            continue
        words = len(_WORD_RE.findall(tx))
        if meta.get("translate_lang") == "latin" and words < 2:
            continue
        score = freq.get(tx.lower(), 1) * 2.0 + min(6.0, float(words if words else ln / 4.0))
        cand_sents.append((score, freq.get(tx.lower(), 1), tx))
    cand_sents.sort(key=lambda z: (-z[0], -z[1], -len(z[2])))
    key_sentences: List[str] = []
    for _, _, tx in cand_sents:
        if tx not in key_sentences:
            key_sentences.append(tx)
        if len(key_sentences) >= 3:
            break

    # 关键词：拉丁词按频次/长度，排除停用词；CJK 文本（非中文情形极少）退化为短语
    wf: Dict[str, int] = {}
    for x in lines:
        for w in _WORD_RE.findall(str(x[1] or "")):
            wl = w.lower()
            if len(wl) < 4 or wl in _STOPWORDS:
                continue
            wf[wl] = wf.get(wl, 0) + 1
    keywords = [w for w, _ in sorted(wf.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))[:max_keywords]]
    if not keywords:
        cjk = {}
        for x in lines:
            for seg in _CJK_RE.findall(str(x[1] or "")):
                if 2 <= len(seg) <= 8:
                    cjk[seg] = cjk.get(seg, 0) + 1
        keywords = [w for w, _ in sorted(cjk.items(), key=lambda kv: (-kv[1], -len(kv[0])))[:max_keywords]]

    queries: List[str] = []
    for q in title_queries[:1] + key_sentences[:2] + keywords[:2]:
        s = str(q or "").strip()
        if s and s not in queries:
            queries.append(s)
    out.update({
        "queries": queries[:max(1, int(max_queries or 4))],
        "title_queries": title_queries,
        "key_sentences": key_sentences,
        "keywords": keywords,
        "snippet_queries": (key_sentences[:2] + keywords[:1])[:3],
    })
    return out


def extract_llm_terms(res: Any) -> List[str]:
    """从 S2/AI 钩子返回里安全提取 2–3 个原语言检索词（只接受短词，不接受整段歌词）。"""
    vals: Any = None
    if isinstance(res, dict):
        if res.get("ok") is False:
            return []
        for k in ("terms", "queries", "llm_terms", "keywords"):
            if isinstance(res.get(k), (list, tuple)):
                vals = res.get(k)
                break
        if vals is None and isinstance(res.get("result"), dict):
            return extract_llm_terms(res.get("result"))
        if vals is None and isinstance(res.get("value"), (list, tuple)):
            vals = res.get("value")
    elif isinstance(res, (list, tuple)):
        vals = res
    if not isinstance(vals, (list, tuple)):
        return []
    out: List[str] = []
    for t in vals:
        if isinstance(t, dict):
            t = t.get("term") or t.get("query") or t.get("text") or ""
        s = re.sub(r"\s+", " ", str(t or "")).strip().strip("\"'`.,;:")
        if not s or len(s) > 48 or "\n" in s:
            continue
        if s not in out:
            out.append(s)
        if len(out) >= 3:
            break
    return out


def merge_llm_clues(clues: Dict[str, Any], terms: Sequence[str], max_queries: int = 4) -> Dict[str, Any]:
    """把 2B 产出的原语言检索词并入线索（标记 llm_terms，调用方据此标注来源）。"""
    out = dict(clues or {})
    llm: List[str] = list(out.get("llm_terms") or [])
    for t in terms or []:
        s = re.sub(r"\s+", " ", str(t or "")).strip().strip("\"'`.,;:")
        if not s or len(s) > 48 or "\n" in s:
            continue
        if s not in llm:
            llm.append(s)
        if len(llm) >= 3:
            break
    out["llm_terms"] = llm
    out["llm_used"] = bool(llm)
    q: List[str] = []
    for x in llm[:2] + list(out.get("queries") or []):
        s = str(x or "").strip()
        if s and s not in q:
            q.append(s)
    out["queries"] = q[:max(1, int(max_queries or 4))]
    return out


def map_translation_to_orig_lines(orig_lines: Sequence[Any], trans_lines: Sequence[Any]) -> Dict[str, Any]:
    """把译文行按时间重叠归属到原词行（每条译文只归属重叠最大的那一行，绝不跨行重复/串行）。"""
    n_orig = len(orig_lines or [])
    mapped: List[str] = [""] * n_orig
    if not orig_lines:
        return {"trans": mapped, "mapped_lines": 0, "total_orig": 0, "coverage": 0.0}
    trans: List[Any] = []
    for x in (trans_lines or []):
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        try:
            t0 = float(x[0])
        except Exception:
            continue
        tx = str(x[1] or "").strip()
        if not tx:
            continue
        t1 = None
        if len(x) > 2 and x[2] not in (None, ""):
            try:
                t1 = float(x[2])
            except Exception:
                t1 = None
        trans.append((t0, t1, tx))
    for t0, t1, tx in trans:
        if t1 is None or t1 <= t0 + 0.05:
            t1 = t0 + 1.2
        best_i, best_ov = -1, 0.15
        for i in range(n_orig):
            x = orig_lines[i]
            if not isinstance(x, (list, tuple)) or len(x) < 2:
                continue
            try:
                l0 = float(x[0])
            except Exception:
                continue
            raw_end = float(x[2]) if len(x) > 2 and x[2] not in (None, "") and _is_num(x[2]) else 0.0
            nxt = l0 + 4.5
            if i + 1 < n_orig:
                nx = orig_lines[i + 1]
                if isinstance(nx, (list, tuple)) and nx and _is_num(nx[0]):
                    nxt = float(nx[0])
            l1 = raw_end if raw_end > l0 + 0.2 else (nxt if nxt > l0 + 0.2 else l0 + 4.0)
            try:
                l1 = min(max(l1, l0 + 1.0), nxt if nxt > l0 + 0.5 else l1)
            except Exception:
                l1 = max(l1, l0 + 1.0)
            ov = min(l1, t1) - max(l0, t0)
            if ov > best_ov:
                best_ov = ov
                best_i = i
        if best_i >= 0:
            mapped[best_i] = (mapped[best_i] + " " + tx).strip()
    n_mapped = sum(1 for x in mapped if x.strip())
    return {
        "trans": mapped,
        "mapped_lines": n_mapped,
        "total_orig": n_orig,
        "coverage": round(n_mapped / float(n_orig), 3) if n_orig else 0.0,
    }


def _dur_of(item: Dict[str, Any], lyr: Any = None) -> float:
    if lyr is not None:
        try:
            return float(lyr._it_dur(item or {}) or 0.0)
        except Exception:
            pass
    try:
        return float((item or {}).get("page_duration") or (item or {}).get("duration") or 0.0)
    except Exception:
        return 0.0


def _title_tokens(item: Dict[str, Any], clues: Optional[Dict[str, Any]] = None) -> set:
    clues = clues or {}
    parts = [str((item or {}).get("title") or ""), str((item or {}).get("owner") or ""),
             str((item or {}).get("tname") or "")]
    for k in ("llm_terms", "title_queries", "keywords"):
        parts.extend([str(x or "") for x in (clues.get(k) or [])])
    blob = " ".join(parts)
    toks = set()
    for w in _WORD_RE.findall(blob):
        wl = w.lower()
        if len(wl) >= 3 and wl not in _STOPWORDS:
            toks.add(wl)
    for c in _CJK_RE.findall(blob):
        toks.add(c)
    return toks


def validate_clue_candidate(item: Dict[str, Any], cand: Dict[str, Any], trans_lines: Sequence[Any],
                            dur: float, lyrics_mod: Any = None,
                            clues: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """线索命中的原词候选校验（防止搜索线索把无关歌/错版本当原词）。"""
    if not isinstance(cand, dict):
        return {"ok": False, "reason": "候选非字典"}
    lines: List[List[Any]] = []
    for x in (cand.get("lines") or []):
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            try:
                t = round(float(x[0]), 2)
            except Exception:
                continue
            tx = str(x[1] or "").strip()
            if tx:
                t1 = round(float(x[2]), 2) if len(x) > 2 and x[2] not in (None, "") and _is_num(x[2]) else None
                lines.append([t, tx, t1])
    if len(lines) < 4:
        return {"ok": False, "reason": "候选原词行数不足(%d)" % len(lines)}
    lines.sort(key=lambda z: z[0])
    min_ratio = None
    if lyrics_mod is not None and hasattr(lyrics_mod, "regular_cover_min_ratio"):
        try:
            min_ratio = lyrics_mod.regular_cover_min_ratio(item or {}, dur)
        except Exception:
            min_ratio = None
    ok_v, why_v = True, ""
    if lyrics_mod is not None and hasattr(lyrics_mod, "_validate_lines"):
        try:
            ok_v, why_v = lyrics_mod._validate_lines(lines, dur, True, min_ratio=min_ratio)
        except Exception:
            ok_v, why_v = True, ""
    if not ok_v:
        return {"ok": False, "reason": "原词候选时间轴不合格：%s" % str(why_v)[:90]}

    o_t = [x[0] for x in lines]
    t_ts = []
    for x in (trans_lines or []):
        if isinstance(x, (list, tuple)) and x and _is_num(x[0]):
            t_ts.append(float(x[0]))
    o_first, o_last = min(o_t), max(o_t)
    o_span = max(1.0, o_last - o_first)
    t_first, t_last = (min(t_ts), max(t_ts)) if t_ts else (o_first, o_last)
    t_span = max(1.0, t_last - t_first)
    overlap = max(0.0, min(o_last, t_last) - max(o_first, t_first)) / max(1.0, min(o_span, t_span))
    line_ratio = len(lines) / float(max(1, len(trans_lines or [])))

    blob = " ".join(str(cand.get(k) or "") for k in ("match", "title", "artist", "track_name"))
    blob_l = blob.lower()
    toks = _title_tokens(item or {}, clues)
    title_related = False
    for tok in toks:
        if _HAN_RE.search(tok):
            if tok in blob:
                title_related = True
                break
        elif tok in blob_l:
            title_related = True
            break
    sn_hits = int(cand.get("snippet_hits") or 0)
    src = str(cand.get("source") or "")
    official = src in ("netease", "kugou", "kuwo", "migu", "lrclib", "bilibili")
    try:
        sc_v = float(cand.get("score") or 0.0)
        ns_v = float(cand.get("name_ns") or 0.0)
    except Exception:
        sc_v, ns_v = 0.0, 0.0
    score_ok = bool(
        overlap >= 0.30 and 0.30 <= line_ratio <= 3.2
        and (title_related or sn_hits >= 2 or (official and sc_v >= 70.0 and ns_v >= 20.0)))
    if not score_ok:
        return {"ok": False,
                "reason": "线索候选与原曲/时间轴不一致（title_related=%s hits=%d overlap=%.2f line_ratio=%.2f）"
                          % (title_related, sn_hits, overlap, line_ratio),
                "overlap": round(overlap, 3), "line_ratio": round(line_ratio, 2)}
    conf = 0.46
    if title_related:
        conf += 0.14
    conf += min(0.16, 0.08 * max(0, sn_hits))
    conf += 0.10 * overlap
    if 0.55 <= line_ratio <= 1.85:
        conf += 0.05
    if official:
        conf += 0.05
    if cand.get("from_clue_search"):
        conf += 0.02
    conf = round(min(0.86, conf), 2)
    return {"ok": True, "confidence": conf, "confidence_label": _conf_label(conf),
            "overlap": round(overlap, 3), "line_ratio": round(line_ratio, 2),
            "title_related": bool(title_related), "snippet_hits": sn_hits, "reason": "线索候选通过校验"}


def default_search_original(item: Dict[str, Any], clues: Dict[str, Any], lyrics_mod: Any = None,
                            timeout_s: float = 8.0) -> List[Dict[str, Any]]:
    """轻量默认线索检索：只走网易云歌曲搜索 + stype=1006 歌词正文反查，最多 4+2 个词、≤6 首取词。

    - 不跑重型回译，不抓整页网页；异常/超时返回 []；
    - 其它曲库/搜索工具可由 S2/S5 通过 search_fn 注入（search_original_via_clues 支持）。
    """
    try:
        import lyrics as lyr  # type: ignore
    except Exception:
        return []
    lyr = lyrics_mod or lyr
    t0 = time.time()
    agg: Dict[str, Dict[str, Any]] = {}

    def _add_songs(term: str, songs: Any, kind: str) -> None:
        if not isinstance(songs, (list, tuple)):
            return
        for rk, s in enumerate(songs[:4]):
            if not isinstance(s, dict) or not s.get("id"):
                continue
            sid = str(s.get("id"))
            e = agg.setdefault(sid, {"song": s, "queries": [], "lyric_hits": 0, "title_hits": 0,
                                     "best_rank": 99, "kinds": []})
            if term not in e["queries"]:
                e["queries"].append(term)
            if kind == "lyric":
                e["lyric_hits"] += 1
            else:
                e["title_hits"] += 1
            e["best_rank"] = min(e["best_rank"], rk)
            if kind not in e["kinds"]:
                e["kinds"].append(kind)

    terms: List[str] = []
    for x in (list(clues.get("title_queries") or [])[:2] + list(clues.get("llm_terms") or [])[:2]
              + list(clues.get("keywords") or [])[:1]):
        s = str(x or "").strip()
        if s and s not in terms:
            terms.append(s)
    for term in terms[:4]:
        if time.time() - t0 > timeout_s:
            break
        try:
            songs = lyr.ne_search(term, limit=5, stype=1) or []
        except Exception:
            songs = []
        _add_songs(term, songs, "title")

    sn_terms: List[str] = []
    for x in (list(clues.get("key_sentences") or [])[:2] + list(clues.get("snippet_queries") or [])[:1]):
        s = str(x or "").strip()
        if s and s not in sn_terms:
            sn_terms.append(s)
    for term in sn_terms[:2]:
        if time.time() - t0 > timeout_s:
            break
        try:
            songs = lyr.ne_search(term, limit=5, stype=1006) or []
        except Exception:
            songs = []
        _add_songs(term, songs, "lyric")

    if not agg:
        return []
    order = sorted(agg.items(),
                   key=lambda kv: (-(kv[1]["lyric_hits"] * 2 + kv[1]["title_hits"]), kv[1]["best_rank"]))[:6]
    out: List[Dict[str, Any]] = []
    for sid, e in order:
        if time.time() - t0 > timeout_s:
            break
        s = e["song"]
        try:
            lrc = lyr.ne_lyric(sid)
        except Exception:
            lrc = ""
        try:
            lines = lyr.parse_lrc(lrc) if lrc else []
        except Exception:
            lines = []
        if len(lines) < 4:
            continue
        ar = s.get("artists") or s.get("ar") or []
        if isinstance(ar, list):
            artist = " / ".join(str(a.get("name") or "") for a in ar if isinstance(a, dict))
        else:
            artist = str(ar or "")
        name = str(s.get("name") or "")
        out.append({
            "source": "netease", "source_name": "网易云音乐", "lines": lines,
            "match": ("%s - %s" % (name, artist)).strip(" -"),
            "title": name, "artist": artist, "song_id": sid,
            "clue_query": (e["queries"][0] if e["queries"] else ""),
            "clue_queries": list(e["queries"]),
            "snippet_hits": int(e["lyric_hits"]),
            "clue_title_hit": bool(e["title_hits"]),
            "from_clue_search": True,
            "score": 60.0 - float(e["best_rank"]),
            "name_ns": 40.0 if e["title_hits"] else 0.0,
        })
    return out


def search_original_via_clues(item: Dict[str, Any], clues: Dict[str, Any], lyrics_mod: Any = None,
                              search_fn: Any = None, trans_lines: Optional[Sequence[Any]] = None,
                              dur: Optional[float] = None, timeout_s: float = 8.0) -> Dict[str, Any]:
    """用线索检索原词候选并校验；search_fn 可注入（离线测试/S2 多源搜索工具）。"""
    clues = clues or {}
    if not (clues.get("queries") or clues.get("snippet_queries") or clues.get("title_queries")):
        return {"ok": False, "reason": "无线索可用"}
    cands: List[Any] = []
    if callable(search_fn):
        try:
            r = search_fn(item or {}, clues)
        except Exception as e:
            return {"ok": False, "reason": "search_fn_error: %s" % str(e)[:80]}
        if isinstance(r, dict):
            if isinstance(r.get("candidates"), list):
                cands = list(r["candidates"])
            elif isinstance(r.get("results"), list):
                cands = list(r["results"])
            elif r.get("ok") and isinstance(r.get("lines"), list):
                cands = [r]
        elif isinstance(r, (list, tuple)):
            cands = list(r)
    else:
        try:
            cands = default_search_original(item or {}, clues, lyrics_mod=lyrics_mod,
                                            timeout_s=float(timeout_s or 8.0))
        except Exception as e:
            return {"ok": False, "reason": "default_search_error: %s" % str(e)[:80]}
    if not cands:
        return {"ok": False, "reason": "no_candidate_from_clues", "tried_queries": list(clues.get("queries") or [])}

    dur_v = float(dur if dur is not None else _dur_of(item or {}, lyrics_mod))
    trans = trans_lines or []
    best = None
    rejects: List[Dict[str, Any]] = []
    for idx, c in enumerate(cands[:10]):
        if not isinstance(c, dict):
            continue
        c = dict(c)
        c.setdefault("source", "netease")
        c.setdefault("source_name", {"netease": "网易云音乐", "kugou": "酷狗音乐", "kuwo": "酷我音乐",
                                     "migu": "咪咕音乐", "lrclib": "LRCLIB"}.get(str(c.get("source")), str(c.get("source"))))
        v = validate_clue_candidate(item or {}, c, trans, dur_v, lyrics_mod=lyrics_mod, clues=clues)
        if not v.get("ok"):
            rejects.append({"idx": idx, "source": c.get("source"), "reason": v.get("reason")})
            continue
        key = (float(v.get("confidence") or 0.0), 1 if v.get("title_related") else 0,
               int(v.get("snippet_hits") or 0), -idx)
        if best is None or key > best[0]:
            best = (key, c, v)
    if best is None:
        return {"ok": False, "reason": "no_candidate_validated", "rejected": rejects[:5],
                "tried_queries": list(clues.get("queries") or [])}
    return {"ok": True, "candidate": best[1], "validation": best[2], "clues": clues,
            "rejected": rejects[:5], "tried_queries": list(clues.get("queries") or [])}


# ---------------------------------------------------------------------------
# 缓存元数据 / 优先级 / 写入与复用保护
# ---------------------------------------------------------------------------

def is_fallback_translation(res: Any) -> bool:
    """是否 B站 AI 翻译轨兜底结果（含历史 bitran 缓存：source='bitran'）。"""
    if not isinstance(res, dict):
        return False
    if res.get("translate_fallback"):
        return True
    if str(res.get("source_priority") or "") == FALLBACK_PRIORITY_TAG:
        return True
    if str(res.get("source") or "") == "bitran":
        return True
    return bool(res.get("is_translate")) and str(res.get("source") or "") in ("", "bitran")


def source_priority_of(res: Any) -> int:
    """来源优先级数值（越高越可信/越优先；译文兜底最低，绝不压过原词）。"""
    if not isinstance(res, dict):
        return 0
    sp = str(res.get("source_priority") or "")
    if sp == CLUE_ORIG_PRIORITY_TAG or res.get("bitran_clue_used"):
        return 82
    if sp == FALLBACK_PRIORITY_TAG or is_fallback_translation(res):
        return 25
    if res.get("confirmed_by_user") or res.get("manual_aligned"):
        return 100
    src = str(res.get("source") or "")
    if src == "instrumental":
        return 100
    if src == "bilibili":
        return 70 if (res.get("ai_sub") or res.get("ai_platform_sub")) else 90
    if src == "bcut":
        return 80
    if src in ("netease", "kugou", "migu", "lrclib", "kuwo"):
        return 76
    if src in ("asr_local", "asr", "smart_mix"):
        return 65
    if src == "bitran":
        return 25
    return 50


def annotate_cache_meta(out: Any, item: Any = None, level: Any = None) -> Dict[str, Any]:
    """给结果补来源优先级/译文兜底 provenance/w56 缓存键（返回新 dict，不改原对象；不覆盖既有语义字段）。"""
    if not isinstance(out, dict):
        return out
    d = dict(out)
    item_ref = item if isinstance(item, dict) and (item.get("bvid") or item.get("key")) else {
        "bvid": d.get("bvid") or d.get("key"), "cid": d.get("cid"), "title": d.get("title") or d.get("match") or d.get("key")}
    if item is not None and isinstance(item, dict):
        item_ref = dict(item_ref)
        for k in ("bvid", "cid", "key", "title"):
            if item.get(k) not in (None, "") and not item_ref.get(k):
                item_ref[k] = item.get(k)
    if is_fallback_translation(d):
        d["translate_fallback"] = True
        d["is_translate"] = True
        d["machine_translated"] = True
        d["source_priority"] = FALLBACK_PRIORITY_TAG
        d["source_priority_rank"] = 25
        meta = d.get("bitran_meta") if isinstance(d.get("bitran_meta"), dict) else {}
        conf = d.get("source_confidence")
        if conf is None:
            conf = meta.get("fallback_confidence", meta.get("confidence", 0.45))
        try:
            conf = float(conf)
        except Exception:
            conf = 0.45
        d["source_confidence"] = round(conf, 2)
        d.setdefault("confidence", _conf_label(conf))
        d.setdefault("bitran_fallback_cached_at", round(time.time(), 3))
        if not d.get("notice"):
            if str(meta.get("kind") or "") == "zh_fallback" or str(d.get("source_name") or "").find("中文") >= 0:
                d["notice"] = "当前为 B 站 AI 翻译轨中文译文兜底（机器翻译，非原唱原词，置信 %s）；未找到原词，可手动换源/重匹配" % d["confidence"]
            else:
                d["notice"] = "当前为 B 站 AI 翻译轨外语译文（机器翻译，非原唱原词，置信 %s）；建议手动选择歌词源或重试" % d["confidence"]
        prov = d.get("provenance") if isinstance(d.get("provenance"), dict) else None
        if not prov or prov.get("ver") != LYRIC_CACHE_VER:
            kind = "bitran_zh_fallback" if (str(meta.get("kind") or "") == "zh_fallback"
                                             or str(d.get("source_name") or "").find("中文") >= 0) else "bitran_foreign_fallback"
            prov = build_provenance(kind, source="bitran", item=item_ref, model_id="bitran", quant="translate",
                                    route=d.get("llm_route"), level=level, confidence=conf,
                                    machine_translated=True, is_original=False,
                                    note="B 站平台 AI 翻译轨（机器翻译译文，非原唱原词）")
        d["provenance"] = prov
        d["w56_cache_ver"] = LYRIC_CACHE_VER
        d["w56_cache_key"] = prov.get("cache_key") or cache_key_of(item_ref, model_id="bitran", quant="translate")
    else:
        if not d.get("source_priority"):
            d["source_priority"] = CLUE_ORIG_PRIORITY_TAG if d.get("bitran_clue_used") else (str(d.get("source") or "") or "unknown")
        d["source_priority_rank"] = source_priority_of(d)
        prov = d.get("provenance") if isinstance(d.get("provenance"), dict) else None
        if not prov or prov.get("ver") != LYRIC_CACHE_VER:
            is_orig = not bool(d.get("is_translate"))
            kind = ("bitran_clue_mapped_original" if d.get("bitran_clue_used") else
                    ("original_with_bitran_bilingual" if (is_orig and isinstance(d.get("trans"), list) and d.get("trans_machine"))
                     else "programmatic_original"))
            prov = build_provenance(kind, source=str(d.get("source") or ""), item=item_ref, model_id="program",
                                    quant="", route=d.get("llm_route"), level=level,
                                    confidence=d.get("source_confidence"), machine_translated=False,
                                    is_original=is_orig,
                                    note=("原词来自曲库/平台；译文为 B 站 AI 翻译轨机器翻译（仅双语对照，不覆盖原词）"
                                          if kind != "programmatic_original" else "程序化/曲库原词（非机器翻译）"))
        d["provenance"] = prov
        d["w56_cache_ver"] = LYRIC_CACHE_VER
        d["w56_cache_key"] = prov.get("cache_key") or cache_key_of(
            item_ref, model_id=str(prov.get("model_id") or "program"), quant=str(prov.get("quant") or ""))
        if d.get("bitran_clue_used"):
            d["bitran_clue_used"] = True
    d.setdefault("cache_ver", LYRIC_CACHE_VER)
    d["w56"] = {
        "cache_ver": LYRIC_CACHE_VER,
        "cache_key": (d.get("provenance") or {}).get("cache_key") or d.get("w56_cache_key") or "",
        "provenance": d.get("provenance") or {},
    }
    return d


def should_reuse_fallback_cache(cur: Any, tier: Optional[str] = None, now: Optional[float] = None) -> bool:
    """P0 缓存命中时：译文兜底缓存是否直接复用（True）还是重新尝试更高优先级原词源（False）。"""
    if not is_fallback_translation(cur):
        return True
    if str(tier or "").upper() == "L3":
        return True       # 最低档只读缓存，不做任何联网重试
    try:
        ttl = float(os.environ.get("BM_W56_BITRAN_RECHECK_TTL") or os.environ.get("BM_W55_BITRAN_RECHECK_TTL") or BITRAN_RECHECK_TTL_S)
    except Exception:
        ttl = BITRAN_RECHECK_TTL_S
    now_v = time.time() if now is None else float(now)
    try:
        at = float(cur.get("bitran_fallback_cached_at") or 0.0)
    except Exception:
        at = 0.0
    if at <= 0:
        return False      # 历史遗留的 bitran 缓存无时间戳 → 允许重试一次升级
    return (now_v - at) < max(60.0, ttl)


def should_preserve_existing_over_fallback(cur: Any, fallback: Any) -> bool:
    """已有更高优先级原词缓存时，绝不用译文兜底替换（强制刷新失败也保留原词缓存）。"""
    if not isinstance(cur, dict) or not cur.get("lines"):
        return False
    if is_fallback_translation(cur):
        return False
    return source_priority_of(cur) > source_priority_of(fallback)


def cache_write_decision(existing: Any, new_res: Any) -> Any:
    """返回 (allow_write, reason)：译文兜底只可写自身/空白缓存；不得覆盖更高优先级原词/手动锁定缓存。"""
    if not isinstance(new_res, dict) or not new_res.get("ok") or not new_res.get("lines"):
        return False, "new_result_empty"
    if is_fallback_translation(new_res):
        if isinstance(existing, dict) and existing.get("lines") and not is_fallback_translation(existing):
            return False, "fallback_not_overwrite_higher_priority"
        return True, "fallback_write_ok"
    if isinstance(existing, dict) and existing.get("lines") and (existing.get("confirmed_by_user") or existing.get("manual_aligned")):
        if not (new_res.get("confirmed_by_user") or new_res.get("manual_aligned")):
            return False, "manual_or_confirmed_protected"
    return True, "ok"


def _fallback_result(item: Dict[str, Any], meta: Dict[str, Any], trans_lines: Sequence[Any]) -> Dict[str, Any]:
    kind = str(meta.get("kind") or "zh_fallback")
    is_zh = (kind == "zh_fallback")
    conf = float(meta.get("fallback_confidence") if not is_zh else meta.get("confidence") or 0.58)
    conf = max(0.20, min(0.64 if is_zh else 0.36, conf))
    try:
        c = float(conf)
    except Exception:
        c = 0.45
    lines_out = []
    for x in trans_lines or []:
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            row = [x[0], x[1]]
            if len(x) > 2 and x[2] not in (None, ""):
                row.append(x[2])
            lines_out.append(row)
    label = meta.get("confidence_label") if is_zh else "low"
    target = str(meta.get("target_lang") or meta.get("translate_lang") or "")
    if is_zh:
        match_s = "平台AI翻译 · %s（中文译文兜底·机器翻译）" % (meta.get("lan_doc") or meta.get("lan") or "中文")
        align_note = "B站平台 AI 翻译轨中文译文兜底（机器翻译译文，非原唱原词，置信 %.2f）" % c
        notice = "当前显示为 B 站 AI 翻译轨中文译文兜底（机器翻译，非原唱原词，置信 %s）；可手动换源或重匹配原词" % label
        source_name = "B站 AI 翻译（中文译文兜底）"
    else:
        match_s = "平台AI翻译 · %s（外语译文·低置信兜底·机器翻译）" % (meta.get("lan_doc") or meta.get("lan") or target or "外语")
        align_note = "B站平台 AI 翻译轨外语译文兜底（低置信，机器翻译，非原唱原词；未命中原词搜索）"
        notice = "当前显示为 B 站 AI 翻译轨外语译文（机器翻译，非原唱原词，置信低）；建议手动选择歌词源或重试"
        source_name = "B站 AI 翻译（外语译文兜底）"
    prov = build_provenance(
        ("bitran_zh_fallback" if is_zh else "bitran_foreign_fallback"), source="bitran", item=item or {},
        model_id="bitran", quant="translate", route=meta.get("llm_route"), level=meta.get("level"),
        confidence=c, machine_translated=True, is_original=False,
        note=("B 站 AI 翻译轨中文译文兜底（机器翻译，非原唱原词）" if is_zh
              else "B 站 AI 翻译轨外语译文低置信兜底（机器翻译，非原唱原词）"))
    ck = prov.get("cache_key") or bitran_cache_key(item or {})
    return {
        "ok": True,
        "key": str((item or {}).get("key") or (item or {}).get("bvid") or ""),
        "source": "bitran",
        "source_name": source_name,
        "match": match_s,
        "lines": lines_out,
        "has_time": True,
        "time_ok": True,
        "is_translate": True,
        "translate_fallback": True,
        "machine_translated": True,
        "trans_machine": True,
        "trans_src": "B站 AI 翻译（机器翻译）",
        "trans_provenance": {"ver": LYRIC_CACHE_VER, "kind": ("bitran_zh_fallback" if is_zh else "bitran_foreign_fallback"),
                             "machine_translated": True, "source": "bitran"},
        "source_priority": FALLBACK_PRIORITY_TAG,
        "source_priority_rank": 25,
        "source_confidence": round(c, 2),
        "confidence": label,
        "bitran_meta": dict(meta),
        "bitran_fallback_cached_at": round(time.time(), 3),
        "lang": str(meta.get("orig_lang_guess") or meta.get("translate_lang") or ""),
        "align_note": align_note,
        "notice": notice,
        "llm_route": (meta.get("llm_route") if isinstance(meta.get("llm_route"), dict) else None),
        "provenance": prov,
        "cache_ver": LYRIC_CACHE_VER,
        "w56_cache_ver": LYRIC_CACHE_VER,
        "w56_cache_key": ck,
        "w56": {"cache_ver": LYRIC_CACHE_VER, "cache_key": ck, "provenance": prov},
    }


def stage_bitran(item: Dict[str, Any], lyrics_mod: Any = None, allow_clue: bool = True,
                 allow_fallback: bool = True, timeout_s: float = 8.0, cur: Any = None,
                 invoke_ai: Any = None, fetch_fn: Any = None, search_fn: Any = None,
                 level: Any = None) -> Dict[str, Any]:
    """orchestrator 单入口：拉翻译轨 → 分类 →（外语）线索找原词/映射 → 否则译文兜底。

    返回 {ok, kind: 'clue_matched_original'|'zh_fallback'|'foreign_clue'|..., result?, reason?, meta?, clues?}。
    - 中文译文：兜底（机器翻译，标来源）或由 attach_bilingual_translation 附加双语；
    - 外语译文：仅作检索线索（可选 bitran_clue 节点经 Capability Router 产检索词），命中按时间重叠映射，不命中保留译文兜底；
    - 绝不写缓存/不打轴为原词/不做整段回译；所有异常转为 ok=False。
    """
    t0 = time.time()
    lyr = lyrics_mod
    if lyr is None:
        try:
            import lyrics as lyr  # type: ignore
        except Exception:
            return {"ok": False, "reason": "lyrics_module_unavailable"}
    item = item or {}
    try:
        sub = fetch_fn(item) if callable(fetch_fn) else lyr._fetch_bili_subtitle(item, "translate")
    except Exception as e:
        return {"ok": False, "reason": "fetch_translate_track_error: %s" % str(e)[:80]}
    if not sub:
        return {"ok": False, "reason": "该视频无平台 AI 翻译轨（无原声字幕时无译文可用）"}
    meta = classify_translate_track(item, sub, lyrics_mod=lyr)
    meta["level"] = (str(level) if level not in (None, "") else None)
    if not meta.get("usable"):
        return {"ok": False, "reason": str(meta.get("reason") or "翻译轨不可用"), "meta": meta}
    subn = _norm_sub(sub, lyr)
    trans_lines = subn["lines"] if subn else []
    clues = None
    clue_attempt = None
    ai_route = None

    if meta.get("kind") == "foreign_clue" and allow_clue and meta.get("usable_clue"):
        clues = build_search_clues(item, sub, meta=meta, lyrics_mod=lyr)
        if callable(invoke_ai):
            payload = {
                "node": "bitran_clue",
                "title": str(item.get("title") or ""),
                "translate_lang": meta.get("translate_lang"),
                "orig_lang_guess": meta.get("orig_lang_guess"),
                "keywords": list(clues.get("keywords") or []),
                "key_sentences": list(clues.get("key_sentences") or [])[:3],
                "sample_lines": [x[1] for x in trans_lines[:10]],
                "max_terms": 3,
                "hint": "只输出 2-3 个原语言检索词（歌名/歌手/关键短语），不要输出或创作歌词",
            }
            try:
                r_ai = invoke_ai("bitran_clue", payload)
            except Exception as e:
                r_ai = {"ok": False, "error": str(e)[:80]}
            terms = extract_llm_terms(r_ai)
            if terms:
                clues = merge_llm_clues(clues, terms)
            if isinstance(r_ai, dict) and not r_ai.get("ok"):
                ai_note = str(r_ai.get("reason") or r_ai.get("error") or "skipped")[:60]
            else:
                ai_note = "ok" if terms else "empty"
            if isinstance(r_ai, dict) and isinstance(r_ai.get("route"), dict) and r_ai.get("route"):
                ai_route = dict(r_ai["route"])
                meta["llm_route"] = dict(ai_route)
            clue_attempt = {"ai_used": bool(terms), "ai_note": ai_note,
                            "model": (str(r_ai.get("model") or "") if isinstance(r_ai, dict) else ""),
                            "route": (dict(ai_route) if ai_route else None)}
        sr = search_original_via_clues(item, clues, lyrics_mod=lyr, search_fn=search_fn,
                                       trans_lines=trans_lines, dur=_dur_of(item, lyr),
                                       timeout_s=float(timeout_s or 8.0))
        if sr.get("ok"):
            best = dict(sr["candidate"])
            val = dict(sr.get("validation") or {})
            mapped = map_translation_to_orig_lines(best.get("lines") or [], trans_lines)
            res = dict(best)
            conf = float(val.get("confidence") or 0.6)
            res.update({
                "ok": True,
                "source_priority": CLUE_ORIG_PRIORITY_TAG,
                "source_priority_rank": 82,
                "source_confidence": round(conf, 2),
                "confidence": val.get("confidence_label") or _conf_label(conf),
                "bitran_clue_used": True,
                "bitran_meta": dict(meta),
                "translate_fallback": False,
                "is_translate": False,
                "machine_translated": False,
                "has_time": True,
                "time_ok": True,
                "trans": mapped["trans"],
                "trans_src": "B站 AI 翻译（机器翻译）",
                "trans_machine": True,
                "trans_provenance": {"ver": LYRIC_CACHE_VER, "kind": "bitran_clue_mapped_bilingual",
                                     "machine_translated": True, "source": "bitran", "coverage": mapped["coverage"]},
                "bitran_trans_coverage": mapped["coverage"],
                "clue_queries": list(clues.get("queries") or []),
                "clue_llm_terms": list(clues.get("llm_terms") or []),
                "clue_match": {
                    "title_related": bool(val.get("title_related")),
                    "snippet_hits": int(val.get("snippet_hits") or 0),
                    "overlap": val.get("overlap"), "line_ratio": val.get("line_ratio"),
                    "mapped_lines": mapped["mapped_lines"], "total_orig": mapped["total_orig"],
                },
                "align_note": "B站 AI 翻译轨仅作检索线索 → 命中曲库原词（%s，置信 %.2f），译文按时间重叠映射为双语对照（机器翻译，不覆盖原词）"
                              % (str(best.get("source_name") or best.get("source") or "LRC"), conf),
                "llm_route": (dict(ai_route) if ai_route else None),
            })
            model_for_key = str((ai_route or {}).get("provider_id") or "bitran")
            quant_for_key = (quant_of_provider(model_for_key) if ai_route else "translate")
            prov = build_provenance(
                "bitran_clue_mapped_original", source=str(best.get("source") or ""), item=item,
                model_id=model_for_key, quant=quant_for_key, route=ai_route, level=level, confidence=conf,
                machine_translated=False, is_original=True,
                note="原词来自曲库命中（B 站 AI 翻译轨仅作检索线索）；trans 为机器翻译，按时间重叠映射为双语对照",
                extra={"trans_machine_translated": True, "trans_source": "bitran",
                       "llm_terms": list(clues.get("llm_terms") or []),
                       "trans_coverage": mapped["coverage"]})
            res["provenance"] = prov
            res["cache_ver"] = LYRIC_CACHE_VER
            res["w56_cache_ver"] = LYRIC_CACHE_VER
            res["w56_cache_key"] = prov.get("cache_key") or ""
            res["w56"] = {"cache_ver": LYRIC_CACHE_VER, "cache_key": res["w56_cache_key"], "provenance": prov}
            return {"ok": True, "kind": "clue_matched_original", "result": res, "clues": clues,
                    "meta": meta, "validation": val, "clue_attempt": clue_attempt,
                    "took": round(time.time() - t0, 2)}
        clue_attempt = dict(clue_attempt or {}, search_ok=False,
                            search_reason=str(sr.get("reason") or "")[:80],
                            tried_queries=list(sr.get("tried_queries") or []))

    if allow_fallback and meta.get("usable_fallback"):
        fres = _fallback_result(item, meta, trans_lines)
        if clues:
            fres["clue_queries"] = list(clues.get("queries") or [])
            fres["clue_attempt"] = dict(clue_attempt or {})
        return {"ok": True, "kind": str(meta.get("kind") or "zh_fallback"), "result": fres,
                "clues": clues, "meta": meta, "clue_attempt": clue_attempt,
                "took": round(time.time() - t0, 2)}

    reason = "翻译轨不足以作为兜底（%s）" % str(meta.get("reason") or "")
    if meta.get("kind") == "foreign_clue" and clue_attempt:
        reason = "线索检索未命中可用原词，且译文不足以兜底"
    return {"ok": False, "reason": reason, "meta": meta, "clues": clues,
            "clue_attempt": clue_attempt, "took": round(time.time() - t0, 2)}


def attach_bilingual_translation(result: Any, item: Any = None, lyrics_mod: Any = None,
                                 fetch_fn: Any = None, level: Any = None) -> Dict[str, Any]:
    """给已有原词结果附加 B 站 AI 翻译轨中文译文作为双语 `trans`（只加 trans，不改 lines/来源/优先级；标机器翻译）。

    条件：结果非 bitran 兜底、翻译轨为中文且可用；已有等长 trans 时不覆盖。异常/无翻译轨原样返回。
    """
    if not isinstance(result, dict) or not result.get("lines"):
        return result
    if is_fallback_translation(result) or str(result.get("source") or "") == "bitran":
        return result
    lyr = lyrics_mod
    if lyr is None:
        try:
            import lyrics as lyr  # type: ignore
        except Exception:
            return result
    it = item if isinstance(item, dict) and item else dict(result)
    try:
        sub = fetch_fn(it) if callable(fetch_fn) else lyr._fetch_bili_subtitle(it, "translate")
    except Exception:
        return result
    if not sub:
        return result
    try:
        meta = classify_translate_track(it, sub, lyrics_mod=lyr)
    except Exception:
        return result
    if meta.get("kind") != "zh_fallback" or not meta.get("usable_fallback"):
        return result
    trans_lines = _real_lines(sub.get("lines") or [], lyr)
    if not trans_lines:
        return result
    mapped = map_translation_to_orig_lines(result.get("lines") or [], trans_lines)
    if not mapped.get("mapped_lines"):
        return result
    out = dict(result)
    old_tr = out.get("trans")
    if isinstance(old_tr, list) and len(old_tr) == len(out.get("lines") or []) and any(str(x or "").strip() for x in old_tr):
        # 已有等长翻译：不覆盖，只标来源 provenance 由 annotate_cache_meta 统一补
        return out
    out["trans"] = mapped["trans"]
    out["trans_src"] = "B站 AI 翻译（机器翻译）"
    out["trans_machine"] = True
    out["trans_provenance"] = {"ver": LYRIC_CACHE_VER, "kind": "bitran_bilingual_trans",
                               "machine_translated": True, "source": "bitran",
                               "coverage": mapped["coverage"], "confidence": meta.get("confidence"),
                               "level": (str(level) if level not in (None, "") else None)}
    out["bitran_bilingual_attached"] = True
    out["bitran_trans_coverage"] = mapped["coverage"]
    out["w56_bilingual"] = {"machine_translated": True, "src": "B站 AI 翻译",
                            "mapped_lines": mapped["mapped_lines"], "total_orig": mapped["total_orig"],
                            "cache_ver": LYRIC_CACHE_VER}
    return out


__all__ = [
    "MODULE_VERSION", "LYRIC_CACHE_VER", "W56_CACHE_VER", "BITRAN_RECHECK_TTL_S",
    "FALLBACK_PRIORITY_TAG", "CLUE_ORIG_PRIORITY_TAG", "cache_key_of", "bitran_cache_key", "title_hash_of",
    "quant_of_provider", "build_provenance", "classify_translate_track", "build_search_clues",
    "extract_llm_terms", "merge_llm_clues", "map_translation_to_orig_lines", "validate_clue_candidate",
    "default_search_original", "search_original_via_clues", "is_fallback_translation", "source_priority_of",
    "annotate_cache_meta", "should_reuse_fallback_cache", "should_preserve_existing_over_fallback",
    "cache_write_decision", "stage_bitran", "attach_bilingual_translation",
]
