# -*- coding: utf-8 -*-
"""W56-B · AI 歌词工作流（约束版） lyric_flow_w56 —— 挂接 `POST /api/lyrics/workflow`。

设计（严格对齐 work/w56_contract/CONTRACT.md §3/§5）：
  * 阶段：plan（程序化健康预检，不依赖 AI）→ select（小模型只做候选枚举/置信度）→
    align（分块，只输出行号锚点）→ verify（程序校验/低置信回退/不覆盖好缓存）。
  * 模型输出**只能是** candidate_id / line_index / anchor / confidence / 枚举词；
    所有阶段走白名单键 + 枚举词表 + 字符串长度扫描，**任何歌词正文夹带一律整包拒收**。
  * 模型调用不走本模块直连：全部委托给注入的 RouterAdapter（默认 GatewayRouterAdapter，
    消费 W56-A 的统一能力路由/网关；路由未合入时返回明确占位错误 → 程序化回退，绝不自己
    fallback 到别的模型）。
  * cache_key = sha1(BV|CID + title_hash + model_id + quant + LYRIC_CACHE_VER)[:16]，
    LYRIC_CACHE_VER='w56-lyr-1'；旧缓存仅在开关关闭（旧路径）时可用。
  * 开关 BM_W56_LYRIC_FLOW：'0'（默认，关）/ 'auto'|'tier'（按档位，BM_W56_LYRIC_FLOW_TIERS=t1,t2,t3）
    / '1'|'on'（手动全局启用）。关闭时 handle_post 返回 flow_disabled，前端/调用方走旧路径。
  * 串烧/长混剪：程序用音频起音/静音边界（缺失时用原曲 LRC 静默间隔）分段 + 原曲 LRC 分段裁切，
    AI 只判每段候选版本；缺时间戳段锚点标 may_drift。
  * 翻译轨只作兜底/检索线索：不进候选枚举、不当原词打轴、不覆盖原词，标 machine_translation。

只写本模块所在目录（work/w56_lyric_flow）；不写生产缓存/生产文件（FlowCacheGuard.commit 默认 write=False）。
"""
from __future__ import annotations

import hashlib
import importlib
import json
import math
import os
import re
import threading
import time
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

MODULE_VERSION = "w56.1.0"

# ---- 开关 / 缓存版本（冻结契约） ----
FLOW_ENV = "BM_W56_LYRIC_FLOW"
FLOW_TIERS_ENV = "BM_W56_LYRIC_FLOW_TIERS"
ROUTER_ENV = "BM_W56_ROUTER"                 # 'off' → 路由/网关明确占位（不调模型，全程序化回退）
ROUTER_MODULE_ENV = "BM_W56_ROUTER_MODULE"   # 默认寻找 W56-A 的 capability_router 模块
LYRIC_CACHE_VER = "w56-lyr-1"

STAGES = ("plan", "select", "align", "verify")
ANCHOR_KINDS = ("line", "gap", "may_drift")
REQ_FIELDS = frozenset({"key", "item", "stage", "asr_lines", "candidates", "window", "strict"})
RESP_FIELDS = ("ok", "stage", "chosen_candidate_id", "confidence", "anchors", "enums",
               "needs_human", "reason", "model_used", "cache_key")

# 与生产 lyric_engine_v2 对齐：模型输出禁止携带的写词字段 / 写保护标记
LLM_FORBIDDEN_TEXT_KEYS = frozenset({
    "selected_lines", "lines", "lyrics", "text", "lrc", "words", "segments", "content",
    "rewrite", "rewritten", "translated_lines", "lyric", "lines_text",
})
PROTECTED_MARKERS = frozenset({
    "manual_aligned", "confirmed_by_user", "lyrics_unreliable", "meme_unreliable",
    "pure_instrumental", "instrumental", "music_only", "is_pure_instrumental",
    "no_lyrics", "protected", "write_protected", "user_confirmed", "manual",
})

# ---- 模型输出白名单（契约 §3：只能枚举/行号/锚点/置信度） ----
SELECT_ALLOWED_KEYS = frozenset({"chosen_candidate_id", "confidence", "anchors", "enums"})
ALIGN_ALLOWED_KEYS = frozenset({"anchors"})
ANCHOR_KEYS = frozenset({"line_index", "start_s", "end_s", "kind"})
SELECT_ENUM_VOCAB = {
    "decision": ("choose", "abstain"),
    "version_tag": ("original", "cover", "live", "instrumental", "remix", "dj", "translation", "unknown"),
    "lang": ("zh", "en", "ja", "ko", "other", "unknown"),
    "reason_code": ("phonetic_match", "title_match", "asr_fit", "low_evidence",
                    "version_mismatch", "translation_only", "ambiguous"),
}
MAX_ENUM_STR_LEN = 24  # 任何字符串值超过该长度视为夹带正文 → 拒收

# 结构化输出 schema（传给网关/适配器；宿主仍会独立复验，不信任模型侧约束）
SELECT_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "chosen_candidate_id": {"type": ["string", "null"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "anchors": {
            "type": "array",
            "items": {
                "type": "object", "additionalProperties": False,
                "properties": {
                    "line_index": {"type": "integer"},
                    "start_s": {"type": "number"},
                    "end_s": {"type": "number"},
                    "kind": {"type": "string", "enum": list(ANCHOR_KINDS)},
                },
                "required": ["line_index"],
            },
        },
        "enums": {
            "type": "object", "additionalProperties": False,
            "properties": {k: {"type": "string", "enum": list(v)} for k, v in SELECT_ENUM_VOCAB.items()},
        },
    },
    "required": ["chosen_candidate_id", "confidence"],
}
ALIGN_JSON_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "anchors": {
            "type": "array",
            "items": {
                "type": "object", "additionalProperties": False,
                "properties": {
                    "line_index": {"type": "integer"},
                    "start_s": {"type": "number"},
                    "end_s": {"type": "number"},
                    "kind": {"type": "string", "enum": list(ANCHOR_KINDS)},
                },
                "required": ["line_index", "start_s", "kind"],
            },
        },
    },
    "required": ["anchors"],
}

DEFAULT_OPTS: Dict[str, Any] = {
    "asr_sample_n": 6,             # select 只喂 3–8 句 ASR 读音/谐音
    "candidates_shown": 5,         # select 只给 3–5 个候选 id/标题/版本
    "candidates_min": 3,
    "select_threshold": 0.60,      # select 置信门槛；低于此回退规则/人工
    "apply_threshold": 0.62,       # verify 采用门槛；低于此不写缓存
    "chunk_lines": 18,             # align 每块 15–30 句
    "chunk_mode": "lines",         # 'lines'（15–30 句）或 'sec'（20–40 秒窗口）
    "chunk_sec": 30.0,             # sec 模式目标窗宽（夹在 20–40）
    "max_asr_window": 24,          # 每块送入的 ASR 时间行上限
    "min_chunk_coverage": 0.40,    # 块内最低锚点覆盖率
    "max_chunk_fail_ratio": 0.50,  # 失败块比例超此 → needs_human
    "max_line_dur": 30.0,          # 单句锚点最长时长（秒）
    "anchor_agree_tol": 6.0,       # 模型锚点 vs 程序化 ASR 直接命中基线的最大容许偏差（秒）；超出保留基线并记 arbitrated
    "win_pad_before": 1.5,
    "win_pad_after": 4.0,
    "max_calls": 16,               # 单次请求模型调用上限（防长歌打爆预算）
    "max_tokens_select": 96,
    "max_tokens_align": 384,
    "timeout_s": 20.0,
    "budget": "auto",
    "allow_gateway": True,
    "use_prod_health": True,       # 复用 smart_lyric.cache_*_health / lyric_orchestrator._has_healthy_text
    "max_medley_segments": 6,
    "medley_min_seg_sec": 20.0,
    "medley_gap_sec": 20.0,
    "medley_max_models": 4,
}


# ---------------------------------------------------------------------------
# 0. 通用小工具
# ---------------------------------------------------------------------------
def _opts(opts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    o = dict(DEFAULT_OPTS)
    if isinstance(opts, dict):
        o.update({k: v for k, v in opts.items() if v is not None})
    return o


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        f = float(v)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _norm_text(s: Any) -> str:
    s = unicodedata.normalize("NFKC", str(s or "")).lower()
    return "".join(ch for ch in s if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def _safe_key(key: Any) -> str:
    return re.sub(r"[^0-9A-Za-z_\-]", "_", str(key or "x"))


def _strip_tones(s: str) -> str:
    d = unicodedata.normalize("NFD", str(s or ""))
    d = "".join(ch for ch in d if unicodedata.category(ch) != "Mn")
    return d.lower()


def _extract_json(text: Any) -> Tuple[Optional[dict], str]:
    s = str(text or "").strip()
    s = re.sub(r"<think>.*?</think>", "", s, flags=re.S).strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json|JSON)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s.strip())
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj, ""
    except Exception:
        pass
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", s):
        try:
            obj, _ = dec.raw_decode(s[m.start():])
            if isinstance(obj, dict):
                return obj, ""
        except Exception:
            continue
    return None, "no_valid_json_object"


_QUOTE_TITLE_RE = re.compile(r"[《「『\"“]([^《》「」『』\"”]{1,40})[》」』\"”]")
_GENERIC_TITLE_RE = re.compile(
    r"(网易云音乐|酷狗音乐|咪咕音乐|qq音乐|lrclib|网易云|酷狗|酷我|咪咕|cover|翻唱|现场|纯享|完整版|"
    r"动态歌词|歌词版|高音质|无损|ai翻唱|dj|live|remix|版|弹唱|降调|加速|慢速|官方|mv|ost|bgm)", re.I)


def _quoted_titles(title: str) -> List[str]:
    out: List[str] = []
    for m in _QUOTE_TITLE_RE.finditer(str(title or "")):
        g = next((x for x in m.groups() if x), "")
        g = re.sub(r"[（(【\[].{0,20}?[）)】\]]", "", g).strip()
        if g and _norm_text(g):
            out.append(g)
    return out


def _book_titles(title: str) -> List[str]:
    return [b.strip() for b in re.findall(r"《([^《》]{1,40})》", str(title or "")) if b and b.strip()]


def _title_matches(title: str, cand_text: str) -> bool:
    """标题与候选名是否相容（沿用 w55/W54 容错：宁可不报错配，也不误杀《别名》主歌名）。"""
    ct = str(cand_text or "").strip()
    if not ct:
        return True
    title = str(title or "")
    nc = _norm_text(ct)
    for q in _quoted_titles(title):
        for x in (q, re.sub(r"[（(【\[].{0,20}?[）)】\]]", "", q)):
            nq = _norm_text(x)
            if not nq:
                continue
            if nq in nc or nc in nq:
                return True
            q2 = _norm_text(re.sub(r"(dj|live|remix|弹唱|降调|加速|慢速|版|翻唱|cover)", "", x))
            if q2 and len(q2) >= 2 and (q2 in nc or nc in q2):
                return True
    nt = _norm_text(title)
    cleaned = _GENERIC_TITLE_RE.sub(" ", ct)
    names: List[str] = []
    for part in re.split(r"[\s/&、,，\-–—_|·]+", cleaned):
        n = _norm_text(part)
        if len(n) >= 3:
            names.append(n)
    whole = _norm_text(cleaned)
    if len(whole) >= 3:
        names.append(whole)
    for n in names:
        if n and (n in nt or nt in n):
            return True
    return not bool(names)


def _script_counts(texts: Iterable[str]) -> Dict[str, int]:
    han = kana = hangul = cyr = latin = 0
    for t in texts or []:
        for ch in str(t or ""):
            o = ord(ch)
            if 0x4E00 <= o <= 0x9FFF:
                han += 1
            elif 0x3040 <= o <= 0x30FF:
                kana += 1
            elif 0xAC00 <= o <= 0xD7AF:
                hangul += 1
            elif 0x0400 <= o <= 0x04FF:
                cyr += 1
            elif ch.isalpha() and o < 0x300:
                latin += 1
    return {"han": han, "kana": kana, "hangul": hangul, "cyr": cyr, "latin": latin}


def _is_gap_line(text: Any) -> bool:
    s = str(text or "").strip()
    if not s:
        return True
    return not any(ch.isalnum() or "\u4e00" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff" for ch in s)


def _round_list(xs: Sequence[float]) -> List[float]:
    return [round(float(x), 2) for x in xs]


# ---------------------------------------------------------------------------
# 1. 开关 / 档位策略
# ---------------------------------------------------------------------------
def flow_policy(env: Optional[Dict[str, str]] = None, tier: Optional[str] = None) -> Dict[str, Any]:
    """BM_W56_LYRIC_FLOW：'0'/off（默认）关；'1'/on 手动全局启用；'auto'/'tier' 按路由档位启用。"""
    e = os.environ if env is None else env
    raw = str(e.get(FLOW_ENV, "0") or "0").strip().lower()
    tiers = [t.strip().lower() for t in str(e.get(FLOW_TIERS_ENV, "t1,t2,t3") or "").split(",") if t.strip()]
    tv = str(tier or "").strip().lower()
    if raw in ("1", "on", "true", "yes", "all"):
        mode, enabled, why = "on", True, "manual_on"
    elif raw in ("auto", "tier", "tiers"):
        mode = "tier"
        if tv and tv in tiers:
            enabled, why = True, "tier_allowed(%s)" % tv
        elif tv:
            enabled, why = False, "tier_not_allowed(%s)" % tv
        else:
            enabled, why = False, "tier_unknown"
    else:
        mode, enabled, why = "off", False, "flag_off"
    return {"mode": mode, "enabled": enabled, "raw": raw, "tiers": tiers, "tier": tv or None, "why": why}


def _next_tier(tier: Any) -> Optional[str]:
    m = {"t0": "t1", "t1": "t2", "t2": "t3"}
    return m.get(str(tier or "").strip().lower())


# ---------------------------------------------------------------------------
# 2. cache_key / 旧缓存兼容
# ---------------------------------------------------------------------------
def song_id_of(key: Any) -> str:
    return str(key or "").strip().split("#", 1)[0]


def _norm_title(title: Any) -> str:
    t = unicodedata.normalize("NFKC", str(title or "")).lower()
    return re.sub(r"\s+", " ", t).strip()


def title_hash(title: Any) -> str:
    return hashlib.sha1(_norm_title(title).encode("utf-8")).hexdigest()[:8]


def cache_key(key: Any, title: Any, model_id: Any = "programmatic", quant: Any = "none") -> str:
    """sha1(BV|CID + title_hash + model_id + quant + LYRIC_CACHE_VER)[:16]（契约 §3）。"""
    material = "|".join([
        song_id_of(key), title_hash(title),
        str(model_id or "programmatic").strip() or "programmatic",
        str(quant or "none").strip() or "none",
        LYRIC_CACHE_VER,
    ])
    return hashlib.sha1(material.encode("utf-8")).hexdigest()[:16]


def cache_key_parts(key: Any, title: Any, model_id: Any = "programmatic", quant: Any = "none") -> Dict[str, Any]:
    return {"bvid": song_id_of(key), "title_hash": title_hash(title),
            "model_id": str(model_id or "programmatic"), "quant": str(quant or "none"),
            "ver": LYRIC_CACHE_VER, "cache_key": cache_key(key, title, model_id, quant)}


def cache_entry_state(entry: Any, ck: str, flow_on: bool = True) -> str:
    """缓存条目可用性：hit / old_rejected（仅开关关闭时旧缓存可用）/ old_allowed / missing。"""
    if not isinstance(entry, dict):
        return "missing"
    if entry.get("lyric_cache_ver") == LYRIC_CACHE_VER and entry.get("cache_key") == ck:
        return "hit"
    return "old_rejected" if flow_on else "old_allowed"


def _cache_dir(env: Optional[Dict[str, str]] = None) -> str:
    e = os.environ if env is None else env
    d = str(e.get("BM_W56_LYRIC_CACHE_DIR") or "").strip()
    if d:
        return d
    prod = str(e.get("BM_PROD_DIR") or "").strip() or \
        r"C:\Users\user\WorkBuddy\2026-11-28-18-17-19\bili_music"
    return os.path.join(prod, "lyrics")


def load_existing_cache(key: Any, env: Optional[Dict[str, str]] = None,
                        cache_dir: Optional[str] = None) -> Dict[str, Any]:
    """只读加载已有歌词缓存（不写任何文件）。"""
    base = cache_dir or _cache_dir(env)
    for kk in (song_id_of(key), str(key or "")):
        if not kk:
            continue
        p = os.path.join(base, _safe_key(kk) + ".json")
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict):
                    return d
            except Exception:
                pass
    return {}


# ---------------------------------------------------------------------------
# 3. 输入规范化
# ---------------------------------------------------------------------------
def _norm_lines(lines: Any) -> List[List[Any]]:
    out: List[List[Any]] = []
    for x in lines or []:
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            try:
                t = float(x[0])
            except (TypeError, ValueError):
                continue
            txt = str(x[1] or "").strip()
            if txt and math.isfinite(t):
                out.append([round(max(0.0, t), 2), txt])
        elif isinstance(x, dict):
            try:
                t = float(x.get("t", x.get("start", x.get("time"))))
            except (TypeError, ValueError):
                continue
            txt = str(x.get("text") or x.get("line") or "").strip()
            if txt and math.isfinite(t):
                out.append([round(max(0.0, t), 2), txt])
    out.sort(key=lambda z: z[0])
    return out


def normalize_asr_lines(asr_lines: Any) -> List[Dict[str, Any]]:
    """ASR 行 → [{t, text}]（接受 [t,text]、[t,text,end]、{t/text}）。"""
    out: List[Dict[str, Any]] = []
    for x in asr_lines or []:
        t = txt = end = None
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            t = _safe_float(x[0], float("nan"))
            txt = str(x[1] or "").strip()
            if len(x) >= 3:
                end = _safe_float(x[2], float("nan"))
        elif isinstance(x, dict):
            t = _safe_float(x.get("t", x.get("start", x.get("time"))), float("nan"))
            txt = str(x.get("text") or x.get("line") or "").strip()
            if x.get("end") is not None:
                end = _safe_float(x.get("end"), float("nan"))
        if txt and math.isfinite(t):
            rec = {"t": round(max(0.0, t), 2), "text": txt}
            if end is not None and math.isfinite(end) and end >= t:
                rec["end"] = round(end, 2)
            out.append(rec)
    out.sort(key=lambda z: z["t"])
    return out


_TRANSLATION_FLAGS = ("translation", "translated", "is_translation", "machine_translation", "mt")
_TRANSLATION_SOURCES = ("translation", "translate", "mt", "translated", "翻译", "机器翻译")


def is_translation_candidate(c: Any) -> bool:
    if not isinstance(c, dict):
        return False
    for k in _TRANSLATION_FLAGS:
        if c.get(k) is True or str(c.get(k) or "").strip().lower() in ("1", "true", "yes"):
            return True
    for k in ("kind", "type", "lang_kind", "source_kind"):
        if str(c.get(k) or "").strip().lower() in ("translation", "translate", "machine_translation", "mt"):
            return True
    if str(c.get("source") or "").strip().lower() in _TRANSLATION_SOURCES:
        return True
    return False


def normalize_candidates(candidates: Any) -> List[Dict[str, Any]]:
    """候选规范化：{id,title,artist,source,version,lang,duration,lines[],times[],translation,raw_lrc}。"""
    out: List[Dict[str, Any]] = []
    for i, c in enumerate(candidates or []):
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or c.get("candidate_id") or c.get("cid") or "").strip()
        if not cid:
            cid = "C%d" % (i + 1)
        raw_lines = c.get("lines") if c.get("lines") is not None else c.get("timed_lines")
        lines: List[str] = []
        times: List[Optional[float]] = []
        if isinstance(raw_lines, list):
            if raw_lines and all(isinstance(x, (list, tuple)) and len(x) >= 2 for x in raw_lines):
                for x in _norm_lines(raw_lines):
                    lines.append(x[1])
                    times.append(x[0])
            else:
                for x in raw_lines:
                    if isinstance(x, dict):
                        txt = str(x.get("text") or "").strip()
                        t = x.get("t", x.get("start"))
                        tf = None if t is None else _safe_float(t, float("nan"))
                        if txt:
                            lines.append(txt)
                            times.append(tf if (tf is not None and math.isfinite(tf)) else None)
                    else:
                        txt = str(x or "").strip()
                        if txt:
                            lines.append(txt)
                            times.append(None)
        dur = c.get("duration", c.get("dur"))
        out.append({
            "id": cid[:MAX_ENUM_STR_LEN],
            "title": str(c.get("title") or c.get("track_name") or c.get("track") or "").strip(),
            "artist": str(c.get("artist") or c.get("artist_name") or "").strip(),
            "source": str(c.get("source") or c.get("source_name") or "").strip(),
            "version": str(c.get("version") or c.get("version_tag") or "").strip(),
            "lang": str(c.get("lang") or c.get("language") or "").strip(),
            "duration": _safe_float(dur) if dur is not None else 0.0,
            "lines": lines,
            "times": times,
            "translation": is_translation_candidate(c),
        })
    return out


def _item_title(item: Any) -> str:
    if not isinstance(item, dict):
        return ""
    for k in ("title", "part", "name"):
        v = str(item.get(k) or "").strip()
        if v:
            return v
    return ""


def _item_duration(item: Any, asr: Sequence[Dict[str, Any]] = (), cached: Any = None) -> float:
    for src in (item if isinstance(item, dict) else {}, cached if isinstance(cached, dict) else {}):
        for k in ("duration", "page_duration", "dur"):
            v = _safe_float(src.get(k), 0.0)
            if v > 0:
                return v
    if asr:
        return float(max(a["t"] for a in asr)) + 5.0
    return 0.0


# ---------------------------------------------------------------------------
# 4. 阶段 plan：程序化健康预检（复用生产 _has_healthy_text / cache_*_health / timeline_suspect）
# ---------------------------------------------------------------------------
def _builtin_health(cached: Dict[str, Any], item: Dict[str, Any], dur: float,
                    asr_lines: Sequence[Any]) -> Dict[str, Any]:
    lines = _norm_lines((cached or {}).get("lines") or [])
    ts = [x[0] for x in lines]
    first = ts[0] if ts else None
    last = ts[-1] if ts else None
    max_gap = max([ts[i] - ts[i - 1] for i in range(1, len(ts))] or [0.0]) if ts else 0.0
    src = str((cached or {}).get("source") or "")
    flags: List[str] = []
    holes = False
    if ts and dur > 60:
        if first is not None and first > max(60.0, dur * 0.08):
            holes = True
            flags.append("late_first(%.1fs)" % first)
        if max_gap > 120.0:
            holes = True
            flags.append("big_gap(%.1fs)" % max_gap)
        if last is not None and last < dur - 60.0:
            holes = True
            flags.append("tail_missing(%.1fs)" % (dur - last))
    timeline_suspect = bool((cached or {}).get("timeline_suspect"))
    if ts and dur > 60 and src not in ("bilibili", "bcut", "bilibili_orig", "asr", "asr_local",
                                       "smart_mix", "long_mix", "mashup", "instrumental"):
        if last is not None and last < dur * 0.55:
            timeline_suspect = True
            flags.append("coverage<55%")
    if (cached or {}).get("retime_unanchored"):
        timeline_suspect = True
        flags.append("retime_unanchored")

    title_mismatch = False
    orig_title = _item_title(item)
    books = _book_titles(orig_title)
    match_txt = " ".join(str((cached or {}).get(k) or "") for k in ("match", "track_name", "title"))
    if books and _norm_text(match_txt) and src in (
            "netease", "kugou", "kuwo", "migu", "lrclib", "qq", "qianqian", "smart_mix"):
        if not _title_matches(orig_title, match_txt):
            title_mismatch = True
            flags.append("title_mismatch(%s vs %s)" % (books[0], match_txt[:30]))

    script_mismatch = False
    c_sc = _script_counts(x[1] for x in lines)
    c_tot = sum(c_sc.values()) or 1
    asr_texts = [str(a.get("text") or "") if isinstance(a, dict) else
                 (str(a[1] or "") if isinstance(a, (list, tuple)) and len(a) >= 2 else "")
                 for a in (asr_lines or [])]
    a_sc = _script_counts(asr_texts)
    a_tot = sum(a_sc.values()) or 1
    if c_tot >= 20:
        if c_sc["kana"] / c_tot > 0.25 and (not a_sc["kana"] or a_sc["kana"] / a_tot < 0.05):
            script_mismatch = True
            flags.append("cache_kana_vs_non_ja")
        if c_sc["hangul"] / c_tot > 0.30 and (not a_sc["hangul"] or a_sc["hangul"] / a_tot < 0.05):
            script_mismatch = True
            flags.append("cache_hangul_vs_non_ko")
        if c_sc["cyr"] / c_tot > 0.30 and (not a_sc["cyr"] or a_sc["cyr"] / a_tot < 0.05):
            script_mismatch = True
            flags.append("cache_cyr_vs_non_cyr")

    content_suspect = bool((cached or {}).get("content_suspect"))
    if asr_texts and lines:
        try:
            sims = []
            for t in asr_texts[:16]:
                best = 0.0
                for _, ln in lines[:120]:
                    s = _phon_sim(t, ln)
                    if s > best:
                        best = s
                sims.append(best)
            if sims:
                cov_f = sum(1 for x in sims if x >= 0.5) / len(sims)
                mean_b = sum(sims) / len(sims)
                if cov_f < 0.15 and mean_b < 0.32:
                    content_suspect = True
                    flags.append("content_mismatch(cov=%.2f mean=%.2f)" % (cov_f, mean_b))
        except Exception:
            pass

    return {
        "n_lines": len(lines), "first_time": first, "last_time": last, "max_gap": round(max_gap, 2),
        "holes": holes, "timeline_suspect": timeline_suspect, "content_suspect": content_suspect,
        "title_mismatch": title_mismatch, "script_mismatch": script_mismatch, "flags": flags,
    }


def _prod_health(cached: Dict[str, Any], item: Dict[str, Any], dur: float,
                 asr_lines: Sequence[Any]) -> Optional[Dict[str, Any]]:
    """复用生产健康检查（只读导入；不可用返回 None）。"""
    out: Dict[str, Any] = {}
    try:
        import smart_lyric as sl  # type: ignore
        title = _item_title(item)
        inst = bool((cached or {}).get("instrumental"))
        try:
            out["cache_timeline_health"] = sl.cache_timeline_health(cached, item, dur, "regular_song", title, inst) or ""
        except Exception:
            out["cache_timeline_health"] = ""
        try:
            out["cache_coverage_health"] = sl.cache_coverage_health(cached, dur, "regular_song", title, inst) or ""
        except Exception:
            out["cache_coverage_health"] = ""
        try:
            out["cache_content_health"] = sl.cache_content_health(
                cached, list(asr_lines or []), dur, title, "regular_song", inst) or ""
        except Exception:
            out["cache_content_health"] = ""
        out["_source"] = "smart_lyric"
    except Exception:
        out = {}
    try:
        import lyric_orchestrator as lo  # type: ignore
        out["has_healthy_text"] = lo._has_healthy_text(cached, item, dur) or ""
        out["_source"] = (out.get("_source") or "") + "+lyric_orchestrator"
    except Exception:
        pass
    return out or None


def plan_precheck(item: Dict[str, Any], existing_cache: Optional[Dict[str, Any]] = None,
                  asr_lines: Optional[Sequence[Any]] = None, dur: Optional[float] = None,
                  opts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    o = _opts(opts)
    cached = existing_cache if isinstance(existing_cache, dict) else {}
    asr_list = list(asr_lines or []) if asr_lines and not isinstance(asr_lines[0], dict) else list(asr_lines or [])
    d = _safe_float(dur, 0.0) or _item_duration(item, normalize_asr_lines(asr_list), cached)
    protected = sorted(k for k in PROTECTED_MARKERS if cached.get(k))
    base = _builtin_health(cached, item or {}, d, asr_list)
    prod = None
    if o.get("use_prod_health", True):
        try:
            prod = _prod_health(cached, item or {}, d, asr_list)
        except Exception:
            prod = None
    if prod:
        for k in ("cache_timeline_health", "cache_coverage_health", "cache_content_health", "has_healthy_text"):
            v = str(prod.get(k) or "")
            if v:
                base["flags"].append("%s:%s" % (k, v[:80]))
        if prod.get("cache_timeline_health"):
            base["timeline_suspect"] = True
        if prod.get("cache_coverage_health"):
            base["holes"] = True
        if prod.get("cache_content_health"):
            base["content_suspect"] = True
        base["prod_health"] = {k: str(v)[:160] for k, v in prod.items() if k != "_source"}
        base["health_source"] = prod.get("_source") or "smart_lyric"
    else:
        base["health_source"] = "builtin"
    base["protected_markers"] = protected
    base["duration"] = d
    bad = bool(base["holes"] or base["timeline_suspect"] or base["content_suspect"]
               or base["title_mismatch"] or base["script_mismatch"])
    base["has_cache"] = bool(cached)
    base["healthy"] = bool(base["n_lines"] >= 4 and not bad)
    base["need_repair"] = bool(cached and bad) or (not cached)
    base["reasons"] = list(base["flags"])
    if protected:
        base["reasons"].append("protected:" + ",".join(protected))
    if base["healthy"]:
        base["reasons"].append("existing_cache_healthy")
    return base


# ---------------------------------------------------------------------------
# 5. 程序化读音相似度 / 规则选版（不调用模型）
# ---------------------------------------------------------------------------
_PHON_CACHE: Dict[str, Tuple[str, ...]] = {}
_USE_PHONETICS = {"v": None}


def _phonetics_enabled() -> bool:
    if _USE_PHONETICS["v"] is None:
        raw = str(os.environ.get("BM_W56_PHONETICS", "1") or "1").strip().lower()
        _USE_PHONETICS["v"] = raw not in ("0", "off", "false", "no")
    return bool(_USE_PHONETICS["v"])


def _phon_key(text: Any) -> Tuple[str, ...]:
    s = _norm_text(text)
    if not s:
        return ()
    hit = _PHON_CACHE.get(s)
    if hit is not None:
        return hit
    toks: Optional[Tuple[str, ...]] = None
    if _phonetics_enabled():
        try:
            import phonetics as _ph  # type: ignore
            r = _ph.annotate(s[:60])
            if isinstance(r, (list, tuple)) and r and isinstance(r[0], str):
                syl = tuple(t for t in re.split(r"\s+", _strip_tones(r[0])) if t)
                if syl:
                    toks = syl
        except Exception:
            toks = None
    if not toks:
        toks = tuple(ch for ch in s)
    _PHON_CACHE[s] = toks
    return toks


def _lcs_len(a: Sequence[str], b: Sequence[str]) -> int:
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b):
            cur.append(prev[j] + 1 if x == y else max(prev[j + 1], cur[j]))
        prev = cur
    return prev[-1]


def _phon_sim(a: Any, b: Any) -> float:
    pa, pb = _phon_key(a), _phon_key(b)
    if not pa or not pb:
        return 0.0
    return _lcs_len(pa, pb) / float(max(len(pa), len(pb)))


def _phonetic_hint(text: Any) -> str:
    if not _phonetics_enabled():
        return ""
    try:
        import phonetics as _ph  # type: ignore
        r = _ph.annotate(str(text or "")[:40])
        if isinstance(r, (list, tuple)) and r and isinstance(r[0], str):
            p = str(r[0])[:48]
            if _norm_text(p) != _norm_text(text):
                return p
    except Exception:
        pass
    return ""


def sample_asr(asr_lines: Sequence[Dict[str, Any]], n: Any = 6) -> List[Dict[str, Any]]:
    """均匀抽 3–8 句 ASR 读音锚点（带读音辅助）。"""
    n = int(_clamp(_safe_float(n, 6), 3, 8))
    clean = [a for a in (asr_lines or []) if isinstance(a, dict) and str(a.get("text") or "").strip()]
    if not clean:
        return []
    m = len(clean)
    if m <= n:
        idxs = list(range(m))
    else:
        idxs = sorted(set(int(round(i * (m - 1) / float(n - 1))) for i in range(n)))
    out = []
    for k, i in enumerate(idxs):
        a = clean[i]
        out.append({"no": k + 1, "t": round(_safe_float(a.get("t")), 2),
                    "text": str(a.get("text") or "")[:36],
                    "phon": _phonetic_hint(a.get("text"))[:48]})
    return out


def rule_score_candidates(cands: Sequence[Dict[str, Any]], item: Any, asr_lines: Any,
                          opts: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    o = _opts(opts)
    asr = normalize_asr_lines(asr_lines)
    sample = sample_asr(asr, o["asr_sample_n"])
    title = _item_title(item)
    scored: List[Dict[str, Any]] = []
    for c in cands:
        rec: Dict[str, Any] = {"id": c["id"], "translation": c["translation"], "title_score": None,
                               "asr_score": None, "total": 0.0, "n_lines": len(c["lines"])}
        if c["translation"]:
            rec["excluded"] = "translation_track"
            scored.append(rec)
            continue
        if title:
            rec["title_score"] = 1.0 if _title_matches(title, " ".join([c["title"], c.get("artist") or ""])) else 0.0
        else:
            rec["title_score"] = 0.5
        lines = c["lines"][:120]
        if sample and lines:
            bests = []
            for a in sample:
                b = 0.0
                for ln in lines:
                    s = _phon_sim(a["text"], ln)
                    if s > b:
                        b = s
                        if b >= 0.999:
                            break
                bests.append(b)
            mean_b = sum(bests) / len(bests)
            cov = sum(1 for b in bests if b >= 0.5) / float(len(bests))
            rec["asr_score"] = round(0.6 * mean_b + 0.4 * cov, 4)
        total = 0.35 * rec["title_score"] + (0.65 * rec["asr_score"] if rec["asr_score"] is not None else 0.10)
        rec["total"] = round(_clamp(total, 0.0, 1.0), 4)
        scored.append(rec)
    scored.sort(key=lambda r: (-r["total"], r["id"]))
    return scored


def rule_pick(scored: Sequence[Dict[str, Any]], opts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    o = _opts(opts)
    elig = [r for r in scored if not r.get("excluded")]
    if not elig:
        return {"candidate_id": None, "confidence": 0.0, "margin": 0.0, "decision": "no_eligible_candidate", "note": ""}
    top = elig[0]
    second = elig[1] if len(elig) > 1 else None
    margin = float(top["total"]) - (float(second["total"]) if second else 0.0)
    if top["total"] <= 0.12:
        return {"candidate_id": None, "confidence": 0.0, "margin": round(margin, 4),
                "decision": "abstain", "note": "rule_no_evidence"}
    conf = (0.25 + 0.45 * float(top["total"]) + 0.30 * _clamp(margin * 2.0, 0.0, 1.0)) * 0.9
    conf = round(_clamp(conf, 0.05, 0.58), 4)
    note = "ambiguous" if (second and margin < 0.03) else ""
    return {"candidate_id": top["id"], "confidence": conf, "margin": round(margin, 4),
            "decision": "rule_top1" if not note else "rule_ambiguous", "note": note}


def pick_briefs(scored: Sequence[Dict[str, Any]], cands: Sequence[Dict[str, Any]],
                opts: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """选 3–5 个候选（按规则分排序；翻译轨排最后且仅在不翻译就凑不满时才会出现）。"""
    o = _opts(opts)
    by_id = {c["id"]: c for c in cands}
    max_n = int(_clamp(_safe_float(o["candidates_shown"], 5), 3, 5))
    min_n = int(_clamp(_safe_float(o["candidates_min"], 3), 1, max_n))
    originals = [r for r in scored if not r.get("excluded") and r["id"] in by_id]
    out = [by_id[r["id"]] for r in originals[:max_n]]
    if len(out) < min_n:
        extras = []
        for r in scored:
            if r.get("excluded") and r["id"] in by_id:
                extras.append(r)
            elif r["id"] in by_id and by_id[r["id"]] not in out:
                extras.append(r)
        for r in extras:
            if len(out) >= min_n:
                break
            out.append(by_id[r["id"]])
    return out


# ---------------------------------------------------------------------------
# 6. 模型输出守卫：白名单 + 枚举词表 + 字符串长度扫描（任何正文夹带整包拒收）
# ---------------------------------------------------------------------------
def parse_model_json(raw: Any) -> Tuple[Optional[dict], str]:
    if isinstance(raw, dict):
        return raw, ""
    return _extract_json(raw)


def _long_strings(obj: Any, limit: int = MAX_ENUM_STR_LEN, path: str = "") -> List[str]:
    hits: List[str] = []
    if isinstance(obj, str):
        if len(obj) > limit or "\n" in obj or "\r" in obj:
            hits.append(path or "$")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            hits.extend(_long_strings(v, limit, ("%s.%s" % (path, k)) if path else str(k)))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            hits.extend(_long_strings(v, limit, "%s[%d]" % (path, i)))
    return hits


def _is_num(v: Any) -> bool:
    return (not isinstance(v, bool)) and isinstance(v, (int, float)) and math.isfinite(float(v))


def validate_select_output(raw: Any, allowed_ids: Sequence[str], n_asr_sample: int = 0,
                           opts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """select 模型输出严格校验；任何不合规 → ok=False（调用方回退规则/人工）。"""
    obj, err = parse_model_json(raw)
    if not isinstance(obj, dict):
        return {"ok": False, "error": "not_json_object:%s" % (err or "empty"), "value": None, "stats": {}}
    keys = set(str(k) for k in obj.keys())
    bad_text = sorted(k for k in keys if k.lower() in LLM_FORBIDDEN_TEXT_KEYS)
    if bad_text:
        return {"ok": False, "error": "text_escape:%s" % ",".join(bad_text), "value": None, "stats": {}}
    extra = sorted(k for k in keys if k not in SELECT_ALLOWED_KEYS)
    if extra:
        return {"ok": False, "error": "schema_extra_key:%s" % ",".join(extra), "value": None, "stats": {}}
    longs = _long_strings(obj)
    if longs:
        return {"ok": False, "error": "text_escape:long_or_multiline_string@%s" % ",".join(longs[:3]),
                "value": None, "stats": {}}
    allowed = [str(x) for x in allowed_ids]
    cid_raw = obj.get("chosen_candidate_id")
    if cid_raw is not None:
        if not isinstance(cid_raw, str) or cid_raw not in allowed:
            return {"ok": False, "error": "chosen_not_allowed:%s" % str(cid_raw)[:20], "value": None, "stats": {}}
    if "confidence" not in obj or not _is_num(obj.get("confidence")):
        return {"ok": False, "error": "bad_confidence", "value": None, "stats": {}}
    conf = float(obj["confidence"])
    if conf < 0.0 or conf > 1.0:
        return {"ok": False, "error": "confidence_out_of_range", "value": None, "stats": {}}
    anchors: List[Dict[str, Any]] = []
    dropped = 0
    if "anchors" in obj and obj["anchors"] is not None:
        arr = obj["anchors"]
        if not isinstance(arr, list):
            return {"ok": False, "error": "anchors_not_list", "value": None, "stats": {}}
        for it in arr:
            if not isinstance(it, dict):
                return {"ok": False, "error": "anchor_not_object", "value": None, "stats": {}}
            ak = set(str(k) for k in it.keys())
            ex = sorted(k for k in ak if k not in ANCHOR_KEYS)
            if ex:
                return {"ok": False, "error": "anchor_extra_key:%s" % ",".join(ex), "value": None, "stats": {}}
            li = it.get("line_index")
            if isinstance(li, bool) or not isinstance(li, int) or li < 0 or li >= int(n_asr_sample):
                dropped += 1
                continue
            kind = it.get("kind", "line")
            if kind is None:
                kind = "line"
            if kind not in ANCHOR_KINDS:
                return {"ok": False, "error": "bad_anchor_kind:%s" % str(kind)[:12], "value": None, "stats": {}}
            an: Dict[str, Any] = {"line_index": li, "kind": kind}
            for tk in ("start_s", "end_s"):
                if it.get(tk) is not None:
                    if not _is_num(it.get(tk)):
                        return {"ok": False, "error": "bad_anchor_time:%s" % tk, "value": None, "stats": {}}
                    an[tk] = round(float(it.get(tk)), 2)
            anchors.append(an)
    enums_out: Dict[str, str] = {}
    if "enums" in obj and obj["enums"] is not None:
        em = obj["enums"]
        if not isinstance(em, dict):
            return {"ok": False, "error": "enums_not_object", "value": None, "stats": {}}
        for k, v in em.items():
            ks = str(k)
            if ks not in SELECT_ENUM_VOCAB:
                return {"ok": False, "error": "enums_unknown_key:%s" % ks[:20], "value": None, "stats": {}}
            if not isinstance(v, str) or v not in SELECT_ENUM_VOCAB[ks]:
                return {"ok": False, "error": "bad_enum_value:%s" % ks, "value": None, "stats": {}}
            enums_out[ks] = v
    return {"ok": True, "error": "", "stats": {"anchors_dropped": dropped}, "value": {
        "chosen_candidate_id": cid_raw, "confidence": round(conf, 4), "anchors": anchors, "enums": enums_out}}


def validate_align_output(raw: Any, allowed_idxs: Sequence[int], win_start: float, win_end: float,
                          duration: float, opts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """align 分块输出严格校验：只允许 {anchors:[{line_index,start_s,end_s?,kind}]}。

    任何夹带正文 / 键越界 / 非单调 / 越界时间 / 覆盖不足 → 整块拒收（调用方回退程序化）。
    """
    o = _opts(opts)
    obj, err = parse_model_json(raw)
    if not isinstance(obj, dict):
        return {"ok": False, "error": "not_json_object:%s" % (err or "empty"), "anchors": [], "stats": {}}
    keys = set(str(k) for k in obj.keys())
    bad_text = sorted(k for k in keys if k.lower() in LLM_FORBIDDEN_TEXT_KEYS)
    if bad_text:
        return {"ok": False, "error": "text_escape:%s" % ",".join(bad_text), "anchors": [], "stats": {}}
    extra = sorted(k for k in keys if k not in ALIGN_ALLOWED_KEYS)
    if extra:
        return {"ok": False, "error": "schema_extra_key:%s" % ",".join(extra), "anchors": [], "stats": {}}
    longs = _long_strings(obj)
    if longs:
        return {"ok": False, "error": "text_escape:long_or_multiline_string@%s" % ",".join(longs[:3]),
                "anchors": [], "stats": {}}
    arr = obj.get("anchors")
    if not isinstance(arr, list) or not arr:
        return {"ok": False, "error": "anchors_missing_or_empty", "anchors": [], "stats": {}}
    allowed = [int(x) for x in allowed_idxs]
    aset = set(allowed)
    if len(arr) > max(1, len(allowed) * 2):
        return {"ok": False, "error": "too_many_anchors", "anchors": [], "stats": {}}
    dur_eff = float(duration) if float(duration or 0) > 0 else max(float(win_end) + 60.0, 3600.0)
    tol = min(8.0, max(3.0, 0.12 * max(1.0, float(win_end) - float(win_start))))
    out: List[Dict[str, Any]] = []
    seen = set()
    for it in arr:
        if not isinstance(it, dict):
            return {"ok": False, "error": "anchor_not_object", "anchors": [], "stats": {}}
        ex = sorted(k for k in (str(k) for k in it.keys()) if k not in ANCHOR_KEYS)
        if ex:
            return {"ok": False, "error": "anchor_extra_key:%s" % ",".join(ex), "anchors": [], "stats": {}}
        li = it.get("line_index")
        if isinstance(li, bool) or not isinstance(li, int):
            return {"ok": False, "error": "bad_line_index", "anchors": [], "stats": {}}
        if li not in aset:
            return {"ok": False, "error": "line_index_out_of_range:%s" % str(li)[:10], "anchors": [], "stats": {}}
        if li in seen:
            return {"ok": False, "error": "duplicate_line_index:%d" % li, "anchors": [], "stats": {}}
        seen.add(li)
        st = it.get("start_s")
        if not _is_num(st):
            return {"ok": False, "error": "bad_start_s", "anchors": [], "stats": {}}
        stf = float(st)
        if stf < 0.0 or stf > dur_eff + 0.5:
            return {"ok": False, "error": "start_s_out_of_duration", "anchors": [], "stats": {}}
        if stf < float(win_start) - tol or stf > float(win_end) + tol:
            return {"ok": False, "error": "start_s_out_of_window", "anchors": [], "stats": {}}
        kind = it.get("kind")
        if kind not in ANCHOR_KINDS:
            return {"ok": False, "error": "bad_kind:%s" % str(kind)[:12], "anchors": [], "stats": {}}
        an: Dict[str, Any] = {"line_index": li, "start_s": round(stf, 2), "kind": kind}
        if it.get("end_s") is not None:
            en = it.get("end_s")
            if not _is_num(en):
                return {"ok": False, "error": "bad_end_s", "anchors": [], "stats": {}}
            enf = float(en)
            if enf < stf - 1e-6:
                return {"ok": False, "error": "end_s_before_start_s", "anchors": [], "stats": {}}
            if enf > dur_eff + 0.5:
                return {"ok": False, "error": "end_s_out_of_duration", "anchors": [], "stats": {}}
            if enf - stf > float(o["max_line_dur"]) + 1e-6:
                return {"ok": False, "error": "line_dur_too_long", "anchors": [], "stats": {}}
            an["end_s"] = round(enf, 2)
        out.append(an)
    out.sort(key=lambda a: a["line_index"])
    prev = None
    for a in out:
        if prev is not None and a["start_s"] < prev["start_s"] - 1e-6:
            return {"ok": False, "error": "non_monotonic", "anchors": [], "stats": {}}
        prev = a
    cov = len(out) / float(max(1, len(allowed)))
    if cov < float(o["min_chunk_coverage"]) - 1e-9:
        return {"ok": False, "error": "coverage_low:%.2f" % cov, "anchors": [], "stats": {}}
    return {"ok": True, "error": "", "anchors": out, "coverage": round(cov, 3),
            "stats": {"received": len(arr), "accepted": len(out)}}


def validate_anchor_sequence(anchors: Any, n_lines: int, duration: float,
                             opts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """verify 阶段：对传入的完整 anchors 做宿主复验（行号覆盖/单调/时长/越界/夹带）。"""
    o = _opts(opts)
    if not isinstance(anchors, list) or not anchors:
        return {"ok": False, "error": "anchors_missing_or_empty", "anchors": []}
    longs = _long_strings(anchors)
    if longs:
        return {"ok": False, "error": "text_escape@%s" % longs[0], "anchors": []}
    dur_eff = float(duration) if float(duration or 0) > 0 else 3600.0
    out: List[Dict[str, Any]] = []
    seen = set()
    for it in anchors:
        if not isinstance(it, dict):
            return {"ok": False, "error": "anchor_not_object", "anchors": []}
        ex = sorted(k for k in (str(k) for k in it.keys()) if k not in ANCHOR_KEYS)
        if ex:
            return {"ok": False, "error": "anchor_extra_key:%s" % ",".join(ex), "anchors": []}
        li = it.get("line_index")
        if isinstance(li, bool) or not isinstance(li, int) or li < 0 or li >= int(n_lines):
            return {"ok": False, "error": "line_index_out_of_range", "anchors": []}
        if li in seen:
            return {"ok": False, "error": "duplicate_line_index", "anchors": []}
        seen.add(li)
        if not _is_num(it.get("start_s")):
            return {"ok": False, "error": "bad_start_s", "anchors": []}
        stf = float(it["start_s"])
        if stf < 0 or stf > dur_eff + 0.5:
            return {"ok": False, "error": "start_s_out_of_duration", "anchors": []}
        kind = it.get("kind")
        if kind not in ANCHOR_KINDS:
            return {"ok": False, "error": "bad_kind", "anchors": []}
        an: Dict[str, Any] = {"line_index": li, "start_s": round(stf, 2), "kind": kind}
        if it.get("end_s") is not None:
            if not _is_num(it.get("end_s")):
                return {"ok": False, "error": "bad_end_s", "anchors": []}
            enf = float(it["end_s"])
            if enf < stf - 1e-6 or enf > dur_eff + 0.5 or enf - stf > float(o["max_line_dur"]) + 1e-6:
                return {"ok": False, "error": "bad_end_s", "anchors": []}
            an["end_s"] = round(enf, 2)
        out.append(an)
    out.sort(key=lambda a: a["line_index"])
    prev = None
    for a in out:
        if prev is not None and a["start_s"] < prev["start_s"] - 1e-6:
            return {"ok": False, "error": "non_monotonic", "anchors": []}
        prev = a
    return {"ok": True, "error": "", "anchors": out}


# ---------------------------------------------------------------------------
# 7. 程序化对齐基线 + 分块
# ---------------------------------------------------------------------------
def _fill_end_s(anchors: List[Dict[str, Any]], duration: float, o: Dict[str, Any]) -> None:
    """为缺少 end_s 的锚点补 end_s（不超过下一锚点 / 单句上限 / 时长）。"""
    dur_eff = float(duration) if float(duration or 0) > 0 else 3600.0
    n = len(anchors)
    for i, a in enumerate(anchors):
        st = float(a["start_s"])
        nxt = float(anchors[i + 1]["start_s"]) if i + 1 < n else None
        lim = min(dur_eff, st + float(o["max_line_dur"]))
        if nxt is not None and nxt > st:
            lim = min(lim, nxt)
        cur = a.get("end_s")
        if cur is None:
            a["end_s"] = round(max(st, lim), 2)
        else:
            a["end_s"] = round(max(st, min(float(cur), lim)), 2)


def base_align(lines: Sequence[str], times: Sequence[Optional[float]], asr_lines: Any,
               duration: float, opts: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """程序化基线对齐（零模型）：ASR 读音贪心单调匹配 → 未匹配行插值标 may_drift。"""
    o = _opts(opts)
    asr = normalize_asr_lines(asr_lines)
    n = len(lines)
    if n == 0:
        return []
    dur = float(duration) if float(duration or 0) > 0 else (float(asr[-1]["t"]) + 8.0 if asr else max(1.0, n * 4.0))
    matched: Dict[int, Dict[str, Any]] = {}
    if asr:
        j0 = 0
        for i, ln in enumerate(lines):
            if _is_gap_line(ln):
                continue
            best_j, best_s = None, 0.0
            upper = min(len(asr), j0 + 14)
            for j in range(j0, upper):
                s = _phon_sim(ln, asr[j]["text"])
                if s > best_s:
                    best_s, best_j = s, j
            if best_j is not None and best_s >= 0.34:
                matched[i] = {"t": float(asr[best_j]["t"]), "asr_j": best_j, "sim": round(best_s, 3)}
                j0 = min(len(asr) - 1, best_j + 1)
    # 候选自带时间（LRC）作为辅助
    own: Dict[int, float] = {}
    for i, t in enumerate(times or []):
        if i < n and t is not None and math.isfinite(float(t)) and float(t) >= 0:
            own[i] = float(t)
    anchors: List[Dict[str, Any]] = []
    known = sorted(matched.keys()) if matched else (sorted(own.keys()) if len(own) >= max(1, n // 2) else [])
    if matched:
        for i in range(n):
            ln = lines[i]
            if i in matched:
                anchors.append({"line_index": i, "start_s": round(max(0.0, matched[i]["t"]), 2),
                                "kind": "gap" if _is_gap_line(ln) else "line", "prov": "programmatic_asr"})
            else:
                anchors.append({"line_index": i, "start_s": None, "kind": "gap" if _is_gap_line(ln) else "may_drift",
                                "prov": "programmatic_interp"})
    elif known:
        for i in range(n):
            if i in own:
                anchors.append({"line_index": i, "start_s": round(max(0.0, own[i]), 2),
                                "kind": "gap" if _is_gap_line(lines[i]) else "line", "prov": "programmatic_candidate_lrc"})
            else:
                anchors.append({"line_index": i, "start_s": None, "kind": "may_drift", "prov": "programmatic_interp"})
    else:
        step = dur / float(max(1, n))
        for i in range(n):
            anchors.append({"line_index": i, "start_s": round(i * step, 2),
                            "kind": "gap" if _is_gap_line(lines[i]) else "may_drift",
                            "prov": "programmatic_spread"})
    # 插值缺失时间
    anchor_pts = [(a["line_index"], a["start_s"]) for a in anchors if a["start_s"] is not None]
    for a in anchors:
        if a["start_s"] is not None:
            continue
        i = a["line_index"]
        prev = None
        nxt = None
        for li, t in anchor_pts:
            if li < i:
                prev = (li, t)
            elif li > i and nxt is None:
                nxt = (li, t)
        if prev is not None and nxt is not None and nxt[0] > prev[0]:
            frac = (i - prev[0]) / float(nxt[0] - prev[0])
            a["start_s"] = round(prev[1] + frac * (nxt[1] - prev[1]), 2)
        elif prev is not None:
            a["start_s"] = round(min(dur, prev[1] + 2.0 * (i - prev[0])), 2)
        elif nxt is not None:
            a["start_s"] = round(max(0.0, nxt[1] - 2.0 * (nxt[0] - i)), 2)
        else:
            a["start_s"] = round(min(dur, i * dur / float(max(1, n))), 2)
    anchors.sort(key=lambda a: a["line_index"])
    # 保单调
    last_t = 0.0
    for a in anchors:
        if a["start_s"] < last_t:
            a["start_s"] = round(last_t, 2)
        last_t = a["start_s"]
    _fill_end_s(anchors, dur, o)
    return anchors


def plan_chunks(lines: Sequence[str], base_anchors: Sequence[Dict[str, Any]], asr_lines: Any,
                duration: float, opts: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """分块：默认 15–30 句（默认 18 句）；chunk_mode='sec' 时按 20–40 秒窗口。"""
    o = _opts(opts)
    n = len(lines)
    if n == 0:
        return []
    asr = normalize_asr_lines(asr_lines)
    base_t = [float(a["start_s"]) for a in base_anchors]
    ranges: List[Tuple[int, int]] = []
    if o.get("chunk_mode") == "sec":
        sec = _clamp(_safe_float(o.get("chunk_sec"), 30.0), 20.0, 40.0)
        start = 0
        while start < n:
            end = start
            while end + 1 < n and (base_t[end + 1] - base_t[start]) <= sec:
                end += 1
            ranges.append((start, end))
            start = end + 1
    else:
        size = int(_clamp(_safe_float(o.get("chunk_lines"), 18), 15, 30))
        start = 0
        while start < n:
            end = min(n - 1, start + size - 1)
            ranges.append((start, end))
            start = end + 1
    chunks: List[Dict[str, Any]] = []
    for k, (s, e) in enumerate(ranges):
        win_start = max(0.0, base_t[s] - float(o["win_pad_before"]))
        if e + 1 < n:
            win_end = min(float(duration) if float(duration or 0) > 0 else base_t[e] + 99.0,
                          max(base_t[e] + float(o["win_pad_after"]), base_t[e + 1]))
        else:
            win_end = (float(duration) if float(duration or 0) > 0 else base_t[e] + 99.0)
        win_end = max(win_end, base_t[e] + float(o["win_pad_after"]))
        asr_win = [a for a in asr if win_start - 1.0 <= a["t"] <= win_end + 1.0][:int(o["max_asr_window"])]
        chunks.append({"index": k, "start_idx": s, "end_idx": e, "idxs": list(range(s, e + 1)),
                       "win_start": round(win_start, 2), "win_end": round(win_end, 2),
                       "asr_window": asr_win, "may_model": bool(asr_win)})
    return chunks


def _select_anchors_to_times(anchors: Sequence[Dict[str, Any]],
                             asr_sample: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """select 模型给出的 ASR 证据行号 → 契约 anchors（指向 ASR 采样行，不指向歌词）。"""
    out = []
    for a in anchors or []:
        li = a.get("line_index")
        if isinstance(li, int) and 0 <= li < len(asr_sample):
            out.append({"line_index": li, "start_s": float(asr_sample[li]["t"]),
                        "end_s": round(float(asr_sample[li]["t"]) + 1.0, 2), "kind": a.get("kind") or "line"})
    out.sort(key=lambda x: x["line_index"])
    return out


# ---------------------------------------------------------------------------
# 8. 统一能力路由 / 网关适配器（W56-A 契约；本模块绝不直连模型/自己 fallback）
# ---------------------------------------------------------------------------
ROUTE_TASKS = ("lyric_select", "lyric_align", "lyric_proofread", "longmix_judge")
_GATEWAY_TASK_MAP = {
    "lyric_select": "lyric_select",
    "lyric_align": "lyric_select",
    "lyric_proofread": "lyric_select",
    "longmix_judge": "longmix_lyric",
}


def build_route_req(task: str = "lyric_select", lang: str = "zh", context_tokens: int = 640,
                    budget: str = "auto", allow_gateway: bool = True, need_json: bool = True,
                    need_vision: bool = False, speed_pref: str = "balanced") -> Dict[str, Any]:
    """契约 §2 能力路由输入。"""
    return {"task": task, "need_json": bool(need_json), "need_vision": bool(need_vision),
            "lang": str(lang or "zh"), "context_tokens": int(max(64, context_tokens)),
            "speed_pref": speed_pref, "budget": str(budget or "auto"), "allow_gateway": bool(allow_gateway)}


class RouterAdapter(object):
    """统一能力路由/网关适配器接口（可注入 mock）。"""
    name = "base"

    def route(self, req: Dict[str, Any]) -> Dict[str, Any]:
        raise NotImplementedError

    def chat(self, task: str, messages: List[Dict[str, Any]], schema: Optional[Dict[str, Any]] = None,
             options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        raise NotImplementedError


def _tier_of_provider(pid: Any) -> Optional[str]:
    s = str(pid or "").strip().lower()
    if not s:
        return None
    if any(x in s for x in ("0_8b", "0.8b", "_2b", "2b_", "tiny", "readonly")):
        return "t0"
    if "4b" in s or "json_fallback" in s:
        return "t1"
    if "9b" in s:
        return "t2"
    if any(x in s for x in ("35b", "gateway", "online", "qwen4", "max", "custom")):
        return "t3"
    return "t1"


def _norm_route(r: Any) -> Dict[str, Any]:
    if not isinstance(r, dict):
        return {"ok": False, "provider_id": None, "tier": None, "fallback": [], "reason": "router_bad_response",
                "capabilities": {}, "budget": None}
    ok = bool(r.get("ok", bool(r.get("provider_id") or r.get("primary"))))
    fb = r.get("fallback")
    if isinstance(fb, str):
        fb = [fb]
    if not isinstance(fb, list):
        fb = []
    return {"ok": ok, "provider_id": r.get("provider_id") or r.get("primary") or None,
            "tier": r.get("tier") or _tier_of_provider(r.get("provider_id") or r.get("primary")),
            "fallback": [str(x) for x in fb][:5], "reason": str(r.get("reason") or r.get("note") or "")[:200],
            "capabilities": r.get("capabilities") if isinstance(r.get("capabilities"), dict) else {},
            "budget": r.get("budget") if isinstance(r.get("budget"), (dict, str)) else None}


class GatewayRouterAdapter(RouterAdapter):
    """默认适配器：消费 W56-A 的 capability_router（若已合入）或生产 ai_capability_gateway 的选型路由。

    route(): 只做路由选型（不调模型）。
    chat():  只调用 W56-A 暴露的网关对话入口（`capability_router.gateway_chat`）或外部绑定的 chat_fn；
             没有就返回明确占位错误 `gateway_chat_unavailable`，**绝不自行直连/自行 fallback 模型**。
    """
    name = "gateway"

    def __init__(self, env: Optional[Dict[str, str]] = None, router_module: Optional[str] = None,
                 chat_fn: Any = None):
        self.env = env
        self._router_module = router_module
        self._chat_fn = chat_fn
        self._mod_loaded = False
        self._mod = None

    def _e(self, k: str, d: str = "") -> str:
        e = os.environ if self.env is None else self.env
        return str(e.get(k, d) or d)

    def _router_mod(self) -> Any:
        if not self._mod_loaded:
            self._mod_loaded = True
            name = self._router_module or self._e(ROUTER_MODULE_ENV, "capability_router")
            try:
                self._mod = importlib.import_module(name)
            except Exception:
                self._mod = None
        return self._mod

    def route(self, req: Dict[str, Any]) -> Dict[str, Any]:
        if self._e(ROUTER_ENV, "auto").strip().lower() in ("off", "0", "none", "disabled"):
            return _norm_route({"ok": False, "reason": "router_placeholder(%s=off)" % ROUTER_ENV})
        mod = self._router_mod()
        if mod is not None:
            for fn_name in ("route", "resolve", "resolve_route"):
                fn = getattr(mod, fn_name, None)
                if callable(fn):
                    try:
                        return _norm_route(fn(req))
                    except Exception as e:
                        return _norm_route({"ok": False, "reason": "router_error:%s: %s" % (e.__class__.__name__, str(e)[:80])})
        try:
            import ai_capability_gateway as gw  # type: ignore
        except Exception as e:
            return _norm_route({"ok": False, "reason": "router_unavailable(gateway import: %s)" % str(e)[:60]})
        task = _GATEWAY_TASK_MAP.get(str(req.get("task") or "lyric_select"), "lyric_select")
        try:
            g = gw.get_gateway()
            r = g.resolve_llm_route(task, budget=str(req.get("budget") or "auto"))
        except Exception as e:
            return _norm_route({"ok": False, "reason": "router_unavailable(%s: %s)" % (e.__class__.__name__, str(e)[:60])})
        primary = r.get("primary") or None
        return _norm_route({
            "ok": bool(primary), "provider_id": primary, "tier": _tier_of_provider(primary),
            "fallback": r.get("fallback") or [], "reason": r.get("reason") or "",
            "capabilities": {"task": task, "need_json": bool(req.get("need_json"))},
            "budget": {"level": r.get("budget"), "est": r.get("est")},
        })

    def chat(self, task: str, messages: List[Dict[str, Any]], schema: Optional[Dict[str, Any]] = None,
             options: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        fn = self._chat_fn
        if fn is None:
            mod = self._router_mod()
            if mod is not None:
                fn = getattr(mod, "gateway_chat", None) or getattr(mod, "w56_gateway_chat", None)
        if not callable(fn):
            # 明确占位：等待 W56-A 暴露 capability_router.gateway_chat 或由 app 注入 chat_fn
            return {"ok": False, "error": "gateway_chat_unavailable", "content": None, "provider_id": None,
                    "model_id": None, "quant": None, "tier": None, "usage": {}}
        try:
            r = fn(task=task, messages=messages, schema=schema, options=options or {})
        except Exception as e:
            return {"ok": False, "error": "gateway_chat_error:%s" % str(e)[:80], "content": None,
                    "provider_id": None, "model_id": None, "quant": None, "tier": None, "usage": {}}
        if not isinstance(r, dict):
            return {"ok": False, "error": "gateway_chat_bad_response", "content": None, "provider_id": None,
                    "model_id": None, "quant": None, "tier": None, "usage": {}}
        return {"ok": bool(r.get("ok", True)), "error": str(r.get("error") or "")[:120],
                "content": r.get("content"), "provider_id": r.get("provider_id"),
                "model_id": r.get("model_id"), "quant": r.get("quant"), "tier": r.get("tier"),
                "usage": r.get("usage") if isinstance(r.get("usage"), dict) else {}}


_ADAPTER_BOUND: Dict[str, Any] = {"adapter": None}


def set_adapter(adapter: Optional[RouterAdapter]) -> None:
    """全局绑定适配器（app.py/网关合入后注入；测试注入 mock）。"""
    _ADAPTER_BOUND["adapter"] = adapter


def get_adapter(adapter: Optional[RouterAdapter] = None) -> RouterAdapter:
    if adapter is not None:
        return adapter
    if _ADAPTER_BOUND["adapter"] is not None:
        return _ADAPTER_BOUND["adapter"]
    return GatewayRouterAdapter()


def _route(adapter: RouterAdapter, task: str, opts: Dict[str, Any], lang: str = "zh",
           context_tokens: int = 640) -> Dict[str, Any]:
    req = build_route_req(task=task, lang=lang, context_tokens=context_tokens, budget=opts.get("budget", "auto"),
                          allow_gateway=bool(opts.get("allow_gateway", True)))
    try:
        r = adapter.route(req)
    except NotImplementedError:
        return _norm_route({"ok": False, "reason": "router_not_implemented"})
    except Exception as e:
        return _norm_route({"ok": False, "reason": "router_exception:%s" % str(e)[:80]})
    return _norm_route(r)


def _chat(adapter: RouterAdapter, task: str, messages: List[Dict[str, Any]], schema: Dict[str, Any],
          opts: Dict[str, Any]) -> Dict[str, Any]:
    options = {"max_tokens": int(opts.get("_max_tokens") or 128), "temperature": 0.0,
               "json_schema": schema, "timeout_s": float(opts.get("timeout_s") or 20.0)}
    try:
        r = adapter.chat(task, messages, schema=schema, options=options)
    except NotImplementedError:
        return {"ok": False, "error": "chat_not_implemented", "content": None, "usage": {}}
    except Exception as e:
        return {"ok": False, "error": "chat_exception:%s" % str(e)[:80], "content": None, "usage": {}}
    if not isinstance(r, dict):
        return {"ok": False, "error": "chat_bad_response", "content": None, "usage": {}}
    out = dict(r)
    out.setdefault("ok", bool(out.get("content")))
    out.setdefault("usage", {})
    out.setdefault("content", None)
    return out


def _route_summary(route: Dict[str, Any]) -> Dict[str, Any]:
    return {"ok": bool(route.get("ok")), "provider_id": route.get("provider_id"), "tier": route.get("tier"),
            "fallback": list(route.get("fallback") or []), "reason": str(route.get("reason") or "")[:160],
            "budget": route.get("budget")}


def _model_used(model_res: Dict[str, Any], route: Dict[str, Any]) -> str:
    parts = [str(model_res.get("provider_id") or route.get("provider_id") or "gateway"),
             str(model_res.get("model_id") or "unknown"),
             str(model_res.get("quant") or "unknown")]
    return "|".join(parts)


def _ck_with_model(key: Any, title: Any, model_res: Optional[Dict[str, Any]],
                   route: Optional[Dict[str, Any]]) -> Tuple[str, Dict[str, Any]]:
    if model_res and model_res.get("ok"):
        mid = str(model_res.get("model_id") or (route or {}).get("provider_id") or "gateway")
        quant = str(model_res.get("quant") or "unknown")
    else:
        mid, quant = "programmatic", "none"
    return cache_key(key, title, mid, quant), cache_key_parts(key, title, mid, quant)


# ---------------------------------------------------------------------------
# 9. 模型消息构造（select 只给候选 id/标题/版本 + 3–8 句 ASR；不给候选歌词）
# ---------------------------------------------------------------------------
SELECT_SYSTEM = (
    "你是歌词候选选择器，只能输出一个 JSON 对象，禁止输出任何歌词原文/改写/解释。\n"
    "只能在给定候选 id 中二选一或放弃；没有把握就放弃并把 confidence 压低。\n"
    '输出格式：{"chosen_candidate_id":"C1"或null,"confidence":0.0~1.0,'
    '"anchors":[{"line_index":ASR样本行号(0起),"kind":"line"}],'
    '"enums":{"decision":"choose|abstain","version_tag":"...","lang":"...","reason_code":"..."}}')
ALIGN_SYSTEM = (
    "你是歌词时间锚点对齐器。输入是编号的候选歌词行（只读）与 ASR 时间行；"
    "你只能输出每个候选行的行号与起始秒，禁止输出、改写、复述任何歌词文本或额外字段。\n"
    '只输出：{"anchors":[{"line_index":整数,"start_s":秒,"end_s":秒(可省),"kind":"line|gap|may_drift"}]}；'
    "行号必须来自给定候选行号，时间必须落在窗口内且随行号单调递增；拿不准的行不要输出（宿主会回退）。")


def build_select_messages(item: Any, asr_sample: Sequence[Dict[str, Any]],
                          briefs: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    title = re.sub(r"\s+", " ", _item_title(item))[:120]
    dur = _item_duration(item)
    parts = [SELECT_SYSTEM, ""]
    parts.append("【视频】标题：%s | 时长：%ss" % (title or "-", int(dur) if dur else "?"))
    parts.append("【ASR读音锚点】（同音错字属正常；括号内是读音辅助）")
    if asr_sample:
        for a in asr_sample:
            s = "%d. %ss %s" % (a["no"], a["t"], a["text"])
            if a.get("phon"):
                s += " (%s)" % a["phon"]
            parts.append(s)
    else:
        parts.append("（无ASR读音，仅按标题/版本判断）")
    parts.append("【候选】（只有 id/标题/版本/行数；没有歌词正文）")
    for c in briefs:
        seg = "- %s | %s | 艺人:%s | 来源:%s | 版本:%s | %s行" % (
            c["id"], c.get("title") or "-", c.get("artist") or "-", c.get("source") or "-",
            c.get("version") or "-", len(c.get("lines") or []))
        if c.get("duration"):
            seg += " | %ss" % int(c["duration"])
        parts.append(seg)
    parts.append('只输出该 JSON：{"chosen_candidate_id":"%s","confidence":0.8,"anchors":[],"enums":{"decision":"choose","version_tag":"unknown","lang":"unknown","reason_code":"asr_fit"}}' % briefs[0]["id"])
    return [{"role": "system", "content": SELECT_SYSTEM}, {"role": "user", "content": "\n".join(parts)}]


def build_align_messages(chunk: Dict[str, Any], lines: Sequence[str]) -> List[Dict[str, Any]]:
    parts = [ALIGN_SYSTEM, ""]
    parts.append("【窗口】%.1fs–%.1fs；候选行号范围 %d–%d（0 起）" % (
        float(chunk["win_start"]), float(chunk["win_end"]), chunk["start_idx"], chunk["end_idx"]))
    parts.append("【候选歌词行（只读；行号|歌词）】")
    for i in chunk["idxs"]:
        parts.append("%d|%s" % (i, str(lines[i])[:60]))
    parts.append("【ASR时间行】（同音错字属正常）")
    for k, a in enumerate(chunk.get("asr_window") or []):
        parts.append("A%d %.1fs %s" % (k + 1, float(a["t"]), str(a.get("text") or "")[:32]))
    parts.append('只输出：{"anchors":[{"line_index":%d,"start_s":%.1f,"kind":"line"}]}；不要输出任何歌词文本。' % (
        chunk["start_idx"], float(chunk["win_start"])))
    return [{"role": "system", "content": ALIGN_SYSTEM}, {"role": "user", "content": "\n".join(parts)}]


# ---------------------------------------------------------------------------
# 10. 响应组装
# ---------------------------------------------------------------------------
def _norm_anchor_out(a: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"line_index": int(a["line_index"]), "start_s": round(float(a["start_s"]), 2)}
    if a.get("end_s") is not None:
        out["end_s"] = round(float(a["end_s"]), 2)
    out["kind"] = str(a.get("kind") or "line")
    return out


def _resp(stage: str, ok: bool, chosen_candidate_id: Any = None, confidence: Any = 0.0,
          anchors: Any = None, enums: Any = None, needs_human: bool = False, reason: str = "",
          model_used: Any = None, cache_key_: str = "") -> Dict[str, Any]:
    """严格按契约 §3 的 10 个顶层字段返回（不增不减）。"""
    an = [_norm_anchor_out(a) for a in (anchors or []) if isinstance(a, dict) and a.get("line_index") is not None]
    an.sort(key=lambda x: x["line_index"])
    r = {
        "ok": bool(ok),
        "stage": stage,
        "chosen_candidate_id": chosen_candidate_id,
        "confidence": round(_clamp(_safe_float(confidence), 0.0, 1.0), 4),
        "anchors": an,
        "enums": enums if isinstance(enums, dict) else {},
        "needs_human": bool(needs_human),
        "reason": str(reason or "")[:300],
        "model_used": model_used,
        "cache_key": str(cache_key_ or ""),
    }
    return r


# ---------------------------------------------------------------------------
# 11. 阶段实现
# ---------------------------------------------------------------------------
def stage_plan(key: str, item: Any, asr_lines: Any, candidates: Any, window: Any,
               opts: Dict[str, Any], env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    item = item if isinstance(item, dict) else {}
    window = window if isinstance(window, dict) else {}
    asr_raw = asr_lines if asr_lines else []
    asr = normalize_asr_lines(asr_raw)
    if "existing_cache" in window:
        cached = window.get("existing_cache") if isinstance(window.get("existing_cache"), dict) else {}
    else:
        cached = load_existing_cache(key, env=env)
    dur = _item_duration(item, asr, cached)
    health = plan_precheck(item, cached, asr_raw, dur, opts)
    if health.get("n_lines", 0) == 0 and not cached:
        # 没有现存缓存时用传入候选评估健康（不调用模型）
        cands = normalize_candidates(candidates)
        best = None
        for c in cands:
            if c["translation"] or not c["lines"]:
                continue
            probe = {"lines": [[t if t is not None else 0.0, ln] for ln, t in zip(c["lines"], c["times"])],
                     "source": "", "timeline_suspect": False}
            h = _builtin_health(probe, item, dur, asr_raw)
            if best is None or (not h["holes"] and not h["timeline_suspect"]) > (not best[1]["holes"] and not best[1]["timeline_suspect"]):
                best = (c["id"], h)
        if best:
            health["candidates_evaluated"] = [{"id": best[0], "n_lines": best[1]["n_lines"],
                                               "holes": best[1]["holes"], "flags": best[1]["flags"]}]
            health["healthy"] = bool(not best[1]["holes"] and not best[1]["timeline_suspect"]
                                     and best[1]["n_lines"] >= 4)
            health["has_cache"] = True
            health["reasons"] = list(best[1]["flags"]) + (["candidate_precheck_only"] if not best[1]["flags"] else [])
    cands = normalize_candidates(candidates)
    scored = rule_score_candidates(cands, item, asr_raw, opts) if cands else []
    allowed_ids = []
    if cands:
        briefs = pick_briefs(scored, cands, opts)
        allowed_ids = [c["id"] for c in briefs]
    decision = "healthy" if health.get("healthy") else ("needs_repair" if health.get("has_cache") else "no_cache")
    enums = {
        "decision": decision,
        "health": {k: health.get(k) for k in ("has_cache", "healthy", "need_repair", "n_lines", "first_time",
                                               "last_time", "max_gap", "holes", "timeline_suspect",
                                               "content_suspect", "title_mismatch", "script_mismatch",
                                               "protected_markers", "flags", "health_source", "reasons")},
        "allowed_candidate_ids": allowed_ids,
        "anchor_kinds": list(ANCHOR_KINDS),
        "provenance": {"plan": health.get("health_source") or "builtin"},
        "cache": {"cache_key": cache_key(key, _item_title(item), "programmatic", "none"),
                  "state": "plan_no_read"},
    }
    if health.get("prod_health"):
        enums["health"]["prod_health"] = health["prod_health"]
    parts = cache_key_parts(key, _item_title(item), "programmatic", "none")
    ck = parts["cache_key"]
    enums["cache_key_parts"] = parts
    reasons = list(health.get("reasons") or [])
    if health.get("has_cache"):
        st = cache_entry_state(cached, ck, flow_on=True)
        enums["cache"]["state"] = st
        if st == "old_rejected":
            reasons.append("old_cache_rejected_by_flow_ver")
    return _resp("plan", ok=True, chosen_candidate_id=None, confidence=0.0, anchors=[], enums=enums,
                 needs_human=False, reason=";".join(reasons) or "ok", model_used=None, cache_key_=ck)


def stage_select(key: str, item: Any, asr_lines: Any, candidates: Any, window: Any,
                 opts: Dict[str, Any], adapter: RouterAdapter, env: Optional[Dict[str, str]] = None,
                 route_pre: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    item = item if isinstance(item, dict) else {}
    window = window if isinstance(window, dict) else {}
    o = opts
    asr_raw = asr_lines or []
    asr = normalize_asr_lines(asr_raw)
    cands = normalize_candidates(candidates)
    title = _item_title(item)
    base_parts = cache_key_parts(key, title, "programmatic", "none")
    base_ck = base_parts["cache_key"]
    enums: Dict[str, Any] = {"decision": "abstain", "allowed_candidate_ids": [], "anchor_kinds": list(ANCHOR_KINDS),
                             "provenance": {}, "rejections": [], "cache_key_parts": base_parts}
    if not cands:
        enums["provenance"]["select"] = "none"
        return _resp("select", ok=False, chosen_candidate_id=None, confidence=0.0, anchors=[], enums=enums,
                     needs_human=True, reason="no_candidates", model_used=None, cache_key_=base_ck)

    scored = rule_score_candidates(cands, item, asr_raw, o)
    pick = rule_pick(scored, o)
    rule_cid, rule_conf = pick.get("candidate_id"), float(pick.get("confidence") or 0.0)
    enums["rule"] = {"chosen_candidate_id": rule_cid, "confidence": round(rule_conf, 4),
                     "margin": pick.get("margin"), "note": pick.get("note"), "scores": scored}

    if all(c["translation"] for c in cands):
        enums["decision"] = "needs_human"
        enums["translation"] = "machine_translation"
        enums["provenance"]["select"] = "translation_only"
        return _resp("select", ok=True, chosen_candidate_id=None, confidence=0.0, anchors=[], enums=enums,
                     needs_human=True, reason="translation_only_fallback(翻译轨仅作兜底/检索线索，不覆盖原词、不当原词打轴)",
                     model_used=None, cache_key_=base_ck)

    briefs = pick_briefs(scored, cands, o)
    ids = [c["id"] for c in briefs]
    enums["allowed_candidate_ids"] = ids
    asr_sample = sample_asr(asr, o["asr_sample_n"])
    enums["asr_sample_n"] = len(asr_sample)

    route = route_pre if (isinstance(route_pre, dict) and route_pre.get("ok")) else \
        _route(adapter, "lyric_select", o, lang="zh", context_tokens=640)
    enums["router"] = _route_summary(route)

    model_res: Optional[Dict[str, Any]] = None
    model_val: Optional[Dict[str, Any]] = None
    if route.get("ok"):
        msgs = build_select_messages(item, asr_sample, briefs)
        o_call = dict(o)
        o_call["_max_tokens"] = int(o.get("max_tokens_select") or 96)
        model_res = _chat(adapter, "lyric_select", msgs, SELECT_JSON_SCHEMA, o_call)
        if model_res.get("ok"):
            v = validate_select_output(model_res.get("content"), ids, len(asr_sample), o)
            if v["ok"]:
                model_val = v["value"]
                enums["anchors_dropped"] = v["stats"].get("anchors_dropped", 0)
                # 翻译轨只作兜底/检索线索：有原词候选时，模型不得把翻译轨选为原词
                _cid = model_val.get("chosen_candidate_id")
                _cm = next((c for c in cands if c["id"] == _cid), None)
                if _cm is not None and _cm["translation"] and any(not c["translation"] for c in cands):
                    enums["rejections"].append("model_rejected:translation_not_allowed_as_original")
                    enums["translation"] = "machine_translation"
                    model_val = None
            else:
                enums["rejections"].append("model_rejected:" + v["error"])
        else:
            enums["rejections"].append("model_call_failed:" + str(model_res.get("error") or "")[:80])
    else:
        enums["rejections"].append("router_unavailable:" + str(route.get("reason") or "")[:80])

    decision = "abstain"
    final_cid: Optional[str] = None
    conf = 0.0
    anchors: List[Dict[str, Any]] = []
    if model_val is not None:
        final_cid = model_val.get("chosen_candidate_id")
        conf = float(model_val.get("confidence") or 0.0)
        anchors = _select_anchors_to_times(model_val.get("anchors") or [], asr_sample)
        enums["model_enums"] = model_val.get("enums") or {}
        if final_cid is None or (model_val.get("enums") or {}).get("decision") == "abstain":
            decision = "abstain"
            final_cid = None
        elif conf < float(o["select_threshold"]):
            decision = "model_low_confidence"
        else:
            decision = "model"
    if decision != "model":
        # 低置信/被拒/不可用 → 程序化规则回退（记录原因）
        if rule_cid is None:
            decision = "abstain"
            final_cid, conf, anchors = None, 0.0, []
        else:
            decision = "fallback_rule"
            final_cid, conf, anchors = rule_cid, rule_conf, []
            enums["rejections"].append("fallback_rule(conf=%.2f)" % rule_conf)

    used_model = model_val is not None
    if used_model:
        ck, parts = _ck_with_model(key, title, model_res, route)
        model_used = _model_used(model_res or {}, route)
    else:
        ck, parts = base_ck, base_parts
        model_used = None
    enums["cache_key_parts"] = parts
    enums["decision"] = decision
    enums["provenance"]["select"] = "model" if decision == "model" else (
        "programmatic_rule" if decision == "fallback_rule" else "none")
    enums["confidence_rule"] = {"select_threshold": float(o["select_threshold"])}
    needs_human = bool(final_cid is None or decision != "model" or conf < float(o["select_threshold"]))
    if needs_human and route.get("tier"):
        nt = _next_tier(route.get("tier"))
        if nt:
            enums["escalate_to"] = nt
    if decision == "model":
        reason = "model_select(cid=%s,conf=%.2f)" % (final_cid, conf)
    elif decision == "abstain":
        reason = ";".join(enums["rejections"] + ["abstain_no_rule_evidence"])
    else:
        reason = ";".join(enums["rejections"] + ["rule_fallback_needs_confirm"])
    return _resp("select", ok=True, chosen_candidate_id=final_cid, confidence=conf, anchors=anchors, enums=enums,
                 needs_human=needs_human, reason=reason, model_used=model_used, cache_key_=ck)


def _merge_global_monotonic(anchors_by_idx: Dict[int, Dict[str, Any]], n: int, duration: float,
                            o: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], int]:
    """按行号归并并强制全局单调（跨块冲突时向后夹紧），补 end_s。"""
    fixes = 0
    out: List[Dict[str, Any]] = []
    last_t = 0.0
    for i in range(n):
        a = anchors_by_idx.get(i)
        if a is None:
            continue
        st = float(a["start_s"])
        if st < last_t - 1e-9:
            st = last_t
            fixes += 1
        last_t = max(last_t, st)
        rec = {"line_index": i, "start_s": round(st, 2), "kind": a.get("kind") or "line",
               "prov": a.get("prov") or "programmatic"}
        if a.get("end_s") is not None:
            rec["end_s"] = round(float(a["end_s"]), 2)
        out.append(rec)
    _fill_end_s(out, duration, o)
    return out, fixes


def stage_align(key: str, item: Any, asr_lines: Any, candidates: Any, window: Any,
                opts: Dict[str, Any], adapter: RouterAdapter, env: Optional[Dict[str, str]] = None,
                route_pre: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    item = item if isinstance(item, dict) else {}
    window = window if isinstance(window, dict) else {}
    o = opts
    asr_raw = asr_lines or []
    asr = normalize_asr_lines(asr_raw)
    cands = normalize_candidates(candidates)
    title = _item_title(item)
    base_parts = cache_key_parts(key, title, "programmatic", "none")
    base_ck = base_parts["cache_key"]
    enums: Dict[str, Any] = {"decision": "fallback_programmatic", "anchor_kinds": list(ANCHOR_KINDS),
                             "provenance": {}, "rejections": [], "cache_key_parts": base_parts}
    if not cands:
        return _resp("align", ok=False, chosen_candidate_id=None, confidence=0.0, anchors=[], enums=enums,
                     needs_human=True, reason="no_candidates", model_used=None, cache_key_=base_ck)

    # 串烧/长混剪分支：音频边界 + 原曲 LRC 分段裁切，AI 只判每段候选版本
    if window.get("medley") or window.get("boundaries") or window.get("segments") or \
            str(item.get("video_type") or "").lower() in ("long_mix", "mashup", "medley") or item.get("medley"):
        return _stage_align_medley(key, item, asr_raw, cands, window, o, adapter, route_pre=route_pre)

    scored = rule_score_candidates(cands, item, asr_raw, o)
    pick = rule_pick(scored, o)
    by_id = {c["id"]: c for c in cands}
    want_cid = window.get("candidate_id") or window.get("chosen_candidate_id")
    chosen: Optional[Dict[str, Any]] = None
    chosen_prov = "rule"
    if want_cid is not None and str(want_cid) in by_id:
        chosen = by_id[str(want_cid)]
        chosen_prov = "window.candidate_id"
    elif pick.get("candidate_id") in by_id:
        chosen = by_id[pick["candidate_id"]]
        chosen_prov = "rule_top1"
    else:
        for c in cands:
            if not c["translation"] and c["lines"]:
                chosen = c
                chosen_prov = "first_original_fallback"
                break
    if chosen is None:
        enums["decision"] = "needs_human"
        enums["translation"] = "machine_translation" if all(c["translation"] for c in cands) else None
        enums["provenance"]["align"] = "blocked"
        return _resp("align", ok=False, chosen_candidate_id=None, confidence=0.0, anchors=[], enums=enums,
                     needs_human=True, reason="translation_only_not_allowed_as_original" if all(
                         c["translation"] for c in cands) else "no_original_candidate_lines",
                     model_used=None, cache_key_=base_ck)
    if chosen["translation"]:
        enums["decision"] = "needs_human"
        enums["translation"] = "machine_translation"
        enums["provenance"]["align"] = "blocked_translation"
        return _resp("align", ok=False, chosen_candidate_id=chosen["id"], confidence=0.0, anchors=[], enums=enums,
                     needs_human=True, reason="translation_track_not_allowed_as_original(不打轴为原词)",
                     model_used=None, cache_key_=base_ck)

    lines = list(chosen["lines"])
    n = len(lines)
    if n == 0:
        return _resp("align", ok=False, chosen_candidate_id=chosen["id"], confidence=0.0, anchors=[], enums=enums,
                     needs_human=True, reason="chosen_candidate_has_no_lines", model_used=None, cache_key_=base_ck)
    dur = _item_duration(item, asr, chosen)
    base = base_align(lines, chosen["times"], asr_raw, dur, o)
    chunks = plan_chunks(lines, base, asr_raw, dur, o)
    only_chunk = window.get("chunk_index")
    if isinstance(only_chunk, int) and 0 <= only_chunk < len(chunks):
        chunks_run = [chunks[only_chunk]]
    else:
        chunks_run = chunks
    enums["chosen_provenance"] = chosen_prov
    enums["rule"] = {"chosen_candidate_id": pick.get("candidate_id"), "confidence": pick.get("confidence"),
                     "scores": scored}
    enums["n_lines"] = n
    enums["n_chunks"] = len(chunks_run)
    enums["duration"] = round(dur, 2)

    need_model = any(c["may_model"] for c in chunks_run)
    route: Dict[str, Any] = {"ok": False, "reason": "no_chunk_needs_model"}
    model_res: Optional[Dict[str, Any]] = None
    model_ok_any = False
    if need_model:
        route = route_pre if (isinstance(route_pre, dict) and route_pre.get("ok")) else \
            _route(adapter, "lyric_align", o, lang="zh", context_tokens=min(2048, 256 + n * 12))
        enums["router"] = _route_summary(route)

    calls = 0
    model_anchors_map: Dict[int, Dict[str, Any]] = {}
    chunk_logs: List[Dict[str, Any]] = []
    rejected: List[str] = []
    chat_failed = False
    base_map = {a["line_index"]: a for a in base}
    agree_tol = _safe_float(o.get("anchor_agree_tol"), 6.0)
    for ch in chunks_run:
        log: Dict[str, Any] = {"index": ch["index"], "line_range": [ch["start_idx"], ch["end_idx"]],
                               "n_lines": len(ch["idxs"]), "n_asr_window": len(ch["asr_window"]),
                               "status": "fallback_programmatic", "provenance": "programmatic", "error": ""}
        use_model = bool(route.get("ok")) and ch["may_model"] and not chat_failed and calls < int(o["max_calls"])
        if use_model:
            msgs = build_align_messages(ch, lines)
            o_call = dict(o)
            o_call["_max_tokens"] = int(o.get("max_tokens_align") or 384)
            calls += 1
            r = _chat(adapter, "lyric_align", msgs, ALIGN_JSON_SCHEMA, o_call)
            if r.get("ok"):
                model_res = model_res or r
                v = validate_align_output(r.get("content"), ch["idxs"], ch["win_start"], ch["win_end"],
                                          dur if dur > 0 else max(ch["win_end"] + 60.0, 3600.0), o)
                if v["ok"]:
                    # 一致性仲裁（依据已有 2B 结果：模型锚点时间误差常大于程序化 ASR 基线）：
                    # 若该行在程序化基线里是“ASR 直接命中”(programmatic_asr)，且模型偏离 > anchor_agree_tol，
                    # 则保留程序化 ASR 时间并记 arbitrated；基线为插值(may_drift)时采信模型锚点。
                    n_arb_chunk = 0
                    for a in v["anchors"]:
                        li = a["line_index"]
                        b = base_map.get(li)
                        if b is not None and b.get("prov") == "programmatic_asr" and \
                                abs(float(a["start_s"]) - float(b["start_s"])) > agree_tol:
                            model_anchors_map[li] = {"start_s": b["start_s"], "end_s": b.get("end_s"),
                                                     "kind": b["kind"], "prov": "programmatic_arbitrated"}
                            n_arb_chunk += 1
                        else:
                            model_anchors_map[li] = {"start_s": a["start_s"], "end_s": a.get("end_s"),
                                                     "kind": a["kind"], "prov": "model"}
                    log.update({"status": "model", "provenance": "model", "accepted": len(v["anchors"]),
                                "arbitrated": n_arb_chunk, "coverage": v.get("coverage")})
                    model_ok_any = True
                else:
                    log.update({"status": "rejected_fallback", "error": v["error"]})
                    rejected.append("chunk_%d:%s" % (ch["index"], v["error"]))
            else:
                err = str(r.get("error") or "chat_failed")[:80]
                chat_failed = True
                log.update({"status": "chat_failed_fallback", "error": err})
                rejected.append("chunk_%d:chat_failed:%s" % (ch["index"], err))
        elif not route.get("ok") and ch["may_model"]:
            log.update({"status": "router_unavailable_fallback",
                        "error": str(route.get("reason") or "")[:80]})
        elif not ch["may_model"]:
            log.update({"status": "no_asr_window_fallback"})
        chunk_logs.append(log)

    # 程序化基线（含被拒块的回退）
    merged: Dict[int, Dict[str, Any]] = {}
    for i in range(n):
        if i in model_anchors_map:
            merged[i] = dict(model_anchors_map[i])
        else:
            b = base_map.get(i)
            if b is None:
                continue
            merged[i] = {"start_s": b["start_s"], "end_s": b.get("end_s"), "kind": b["kind"],
                         "prov": "programmatic_fallback" if (route.get("ok") and any(c["may_model"] for c in chunks_run))
                         else "programmatic"}
    anchors, fixes = _merge_global_monotonic(merged, n, dur, o)
    n_model = sum(1 for a in anchors if a.get("prov") == "model")
    n_arb = sum(1 for a in anchors if a.get("prov") == "programmatic_arbitrated")
    n_fb = sum(1 for a in anchors if a.get("prov") == "programmatic_fallback")
    n_prog = sum(1 for a in anchors if a.get("prov") == "programmatic")
    trusted_ratio = sum(1 for a in anchors if a.get("kind") == "line") / float(max(1, n))
    coverage = len(anchors) / float(max(1, n))
    model_ratio = (n_model + 0.5 * n_arb) / float(max(1, n))
    ran_chunks = [c for c in chunk_logs if c["n_asr_window"] > 0]
    fail_chunks = [c for c in ran_chunks if c["status"] not in ("model",)]
    chunk_fail_ratio = (len(fail_chunks) / float(len(ran_chunks))) if ran_chunks else 0.0
    conf = 0.6 * trusted_ratio + 0.25 * coverage + 0.15 * model_ratio
    if (n_model + n_arb) == 0:
        conf *= 0.72
    if chunk_fail_ratio > float(o["max_chunk_fail_ratio"]):
        conf *= 0.8
    conf = _clamp(conf, 0.05, 0.98)
    needs_human = bool((n_model + n_arb) == 0 or chunk_fail_ratio > float(o["max_chunk_fail_ratio"])
                       or trusted_ratio < 0.5)
    if model_ok_any and model_res is not None:
        ck, parts = _ck_with_model(key, title, model_res, route)
        model_used = _model_used(model_res, route)
    else:
        ck, parts = base_ck, base_parts
        model_used = None
    enums["cache_key_parts"] = parts
    enums["decision"] = "model_align" if (model_ok_any and (n_model + n_arb) > 0) else "fallback_programmatic"
    enums["provenance"]["align"] = {"model_anchors": n_model, "arbitrated_anchors": n_arb,
                                    "programmatic_fallback_anchors": n_fb,
                                    "programmatic_anchors": n_prog, "chunks": chunk_logs}
    enums["chunk_fail_ratio"] = round(chunk_fail_ratio, 3)
    enums["global_monotonic_fixes"] = fixes
    enums["rejections"] = rejected
    enums["metrics"] = {"trusted_ratio": round(trusted_ratio, 3), "coverage": round(coverage, 3),
                        "model_ratio": round(model_ratio, 3)}
    if needs_human and route.get("tier"):
        nt = _next_tier(route.get("tier"))
        if nt:
            enums["escalate_to"] = nt
    reasons = []
    if model_ok_any:
        reasons.append("model_anchors=%d/%d" % (n_model, n))
        if n_arb:
            reasons.append("arbitrated=%d(偏离ASR基线>%gs，保留程序化)" % (n_arb, agree_tol))
    else:
        reasons.append("fallback_programmatic")
    if rejected:
        reasons.append("rejected:" + ",".join(rejected[:6]))
    if chunk_fail_ratio > 0:
        reasons.append("chunk_fail_ratio=%.2f" % chunk_fail_ratio)
    if fixes:
        reasons.append("monotonic_fixes=%d" % fixes)
    return _resp("align", ok=True, chosen_candidate_id=chosen["id"], confidence=conf, anchors=anchors,
                 enums=enums, needs_human=needs_human, reason=";".join(reasons), model_used=model_used,
                 cache_key_=ck)


def stage_verify(key: str, item: Any, asr_lines: Any, candidates: Any, window: Any,
                 opts: Dict[str, Any], adapter: Optional[RouterAdapter] = None,
                 env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    item = item if isinstance(item, dict) else {}
    window = window if isinstance(window, dict) else {}
    o = opts
    asr_raw = asr_lines or []
    asr = normalize_asr_lines(asr_raw)
    cands = normalize_candidates(candidates)
    title = _item_title(item)
    base_parts = cache_key_parts(key, title, "programmatic", "none")
    base_ck = base_parts["cache_key"]
    enums: Dict[str, Any] = {"decision": "needs_human", "anchor_kinds": list(ANCHOR_KINDS),
                             "provenance": {"verify": "programmatic"}, "rejections": [],
                             "cache_key_parts": base_parts}
    if not cands and not window.get("anchors"):
        return _resp("verify", ok=False, chosen_candidate_id=None, confidence=0.0, anchors=[], enums=enums,
                     needs_human=True, reason="no_candidates_and_no_anchors", model_used=None, cache_key_=base_ck)
    scored = rule_score_candidates(cands, item, asr_raw, o) if cands else []
    pick = rule_pick(scored, o) if scored else {"candidate_id": None, "confidence": 0.0}
    by_id = {c["id"]: c for c in cands}
    want_cid = window.get("chosen_candidate_id") or window.get("candidate_id") or pick.get("candidate_id")
    chosen = by_id.get(str(want_cid)) if want_cid is not None else None
    if chosen is None:
        for c in cands:
            if not c["translation"] and c["lines"]:
                chosen = c
                break
    if chosen is None or not chosen.get("lines"):
        if window.get("anchors"):
            return _resp("verify", ok=False, chosen_candidate_id=None, confidence=0.0, anchors=[], enums=enums,
                         needs_human=True, reason="no_candidate_lines_to_verify", model_used=None, cache_key_=base_ck)
        enums["translation"] = "machine_translation" if (cands and all(c["translation"] for c in cands)) else None
        return _resp("verify", ok=False, chosen_candidate_id=None, confidence=0.0, anchors=[], enums=enums,
                     needs_human=True, reason="translation_only_fallback" if enums["translation"] else "no_candidate_lines",
                     model_used=None, cache_key_=base_ck)
    lines = list(chosen["lines"])
    n = len(lines)
    dur = _item_duration(item, asr, chosen)
    dur_eff = dur if dur > 0 else 3600.0

    # 1) 锚点：优先复验传入 anchors（来自 align），失败/未传 → 程序化基线
    anchors_in = window.get("anchors")
    anchor_source = "programmatic_base"
    anchors: List[Dict[str, Any]] = []
    anchors_rejected = ""
    if anchors_in is not None:
        va = validate_anchor_sequence(anchors_in, n, dur_eff, o)
        if va["ok"]:
            anchors = va["anchors"]
            anchor_source = "window.anchors"
            anchors = [dict(a, prov="window") for a in anchors]
            _fill_end_s(anchors, dur_eff, o)
        else:
            anchors_rejected = va["error"]
            enums["rejections"].append("anchors_rejected:" + anchors_rejected)
    if not anchors:
        anchors = [dict(a) for a in base_align(lines, chosen["times"], asr_raw, dur, o)]
        anchors, _fix = _merge_global_monotonic({a["line_index"]: a for a in anchors}, n, dur, o)
        anchor_source = "programmatic_base"

    # 2) 程序检查：空洞 / may_drift / 语种 / 标题错配 / 既有缓存健康
    ts = [float(a["start_s"]) for a in anchors]
    first = ts[0] if ts else None
    last = ts[-1] if ts else None
    max_gap = max([ts[i] - ts[i - 1] for i in range(1, len(ts))] or [0.0]) if ts else 0.0
    holes, hole_flags = False, []
    if dur > 60 and ts:
        if first is not None and first > max(60.0, dur * 0.08):
            holes = True
            hole_flags.append("late_first(%.1fs)" % first)
        if max_gap > 120.0:
            holes = True
            hole_flags.append("big_gap(%.1fs)" % max_gap)
        if last is not None and last < dur - 60.0:
            holes = True
            hole_flags.append("tail_missing(%.1fs)" % (dur - last))
    n_drift = sum(1 for a in anchors if a.get("kind") == "may_drift")
    drift_ratio = n_drift / float(max(1, len(anchors)))
    n_line = sum(1 for a in anchors if a.get("kind") == "line")
    trusted_ratio = n_line / float(max(1, n))
    coverage = len(anchors) / float(max(1, n))

    # 标题错配
    title_mismatch = False
    books = _book_titles(title)
    cand_name = " ".join([chosen["title"], chosen.get("artist") or ""])
    if books and _norm_text(cand_name) and not _title_matches(title, cand_name):
        title_mismatch = True
    # 脚本/语种错配
    script_mismatch = False
    c_sc = _script_counts(lines)
    c_tot = sum(c_sc.values()) or 1
    asr_texts = [a["text"] for a in asr]
    a_sc = _script_counts(asr_texts)
    a_tot = sum(a_sc.values()) or 1
    if asr_texts and c_tot >= 20:
        if c_sc["kana"] / c_tot > 0.25 and a_sc["kana"] / a_tot < 0.05:
            script_mismatch = True
        if c_sc["hangul"] / c_tot > 0.30 and a_sc["hangul"] / a_tot < 0.05:
            script_mismatch = True
        if c_sc["cyr"] / c_tot > 0.30 and a_sc["cyr"] / a_tot < 0.05:
            script_mismatch = True

    # 既有缓存健康（保护好缓存）
    if "existing_cache" in window:
        cached = window.get("existing_cache") if isinstance(window.get("existing_cache"), dict) else {}
    else:
        cached = load_existing_cache(key, env=env)
    health = plan_precheck(item, cached, asr_raw, dur, o) if cached else plan_precheck(item, {}, asr_raw, dur, o)
    cache_protected = bool(health.get("protected_markers"))
    cache_healthy = bool(health.get("has_cache") and health.get("healthy"))

    # 3) 置信度：锚点质量 + 传入的 selection/align 置信度取最小
    anchor_conf = 0.6 * trusted_ratio + 0.25 * coverage + (0.15 if window.get("model_anchors") else 0.0)
    parts = [anchor_conf]
    for k in ("selection_confidence", "align_confidence", "confidence"):
        if _is_num(window.get(k)):
            parts.append(float(window.get(k)))
    conf = _clamp(min(parts), 0.05, 1.0)
    low_conf = conf < float(o["apply_threshold"])

    # 4) 决策
    blocking: List[str] = []
    if anchors_rejected:
        blocking.append("anchors_rejected:%s" % anchors_rejected)
    if low_conf:
        blocking.append("low_confidence(%.2f<%.2f)" % (conf, float(o["apply_threshold"])))
    if holes:
        blocking.append("holes:" + ",".join(hole_flags))
    if drift_ratio > 0.35:
        blocking.append("may_drift_ratio_high(%.2f)" % drift_ratio)
    if title_mismatch:
        blocking.append("title_mismatch(%s vs %s)" % (books[0] if books else "?", cand_name[:24]))
    if script_mismatch:
        blocking.append("script_mismatch")
    if chosen["translation"]:
        blocking.append("translation_track_not_original")
        enums["translation"] = "machine_translation"
    overwrite_block = []
    if cache_protected:
        overwrite_block.append("cache_protected:" + ",".join(health.get("protected_markers") or []))
    if cache_healthy:
        overwrite_block.append("existing_cache_healthy")
    if cache_healthy and health.get("flags"):
        overwrite_block.append("existing_cache_flags:" + ",".join(str(x)[:40] for x in health["flags"][:3]))
    should_apply = bool(not blocking and not overwrite_block)
    needs_human = bool(blocking)
    if chosen["translation"]:
        decision = "needs_human"
    elif should_apply:
        decision = "apply_ready"
    elif low_conf and not holes and not title_mismatch and not script_mismatch:
        decision = "preview_low_confidence"
    elif not blocking:
        decision = "keep_existing"
    else:
        decision = "needs_human"

    # cache_key：如果上游传了 model_used 则沿用（保证 verify 与 align 同 key）
    model_used_in = window.get("model_used") if isinstance(window.get("model_used"), str) else None
    if model_used_in and model_used_in.count("|") >= 2:
        _p = model_used_in.split("|")
        parts_ck = cache_key_parts(key, title, _p[1], _p[2])
        ck = parts_ck["cache_key"]
        model_used = model_used_in
    else:
        ck, parts_ck = base_ck, base_parts
        model_used = None

    enums.update({
        "decision": decision,
        "checks": {
            "holes": holes, "hole_flags": hole_flags,
            "first_time": first, "last_time": last, "max_gap": round(max_gap, 2),
            "may_drift_ratio": round(drift_ratio, 3), "trusted_ratio": round(trusted_ratio, 3),
            "coverage": round(coverage, 3), "anchor_source": anchor_source,
            "title_mismatch": title_mismatch, "script_mismatch": script_mismatch,
            "existing_cache_healthy": cache_healthy, "cache_protected": cache_protected,
            "cache_flags": health.get("flags") or [],
            "low_confidence": low_conf, "apply_threshold": float(o["apply_threshold"]),
            "blocking": blocking, "overwrite_block": overwrite_block,
        },
        "policy": {"should_apply": should_apply, "write_cache": should_apply,
                   "protect_good_cache": bool(cache_healthy or cache_protected),
                   "why_not": (blocking + overwrite_block)},
        "provenance": {"verify": "programmatic", "anchors": anchor_source,
                       "chosen_candidate": "window" if window.get("chosen_candidate_id") else "rule",
                       "model_used": model_used},
        "cache_key_parts": parts_ck,
    })
    enums["rejections"] = list(enums.get("rejections") or [])
    reason = "apply_ready" if should_apply else ";".join(blocking + overwrite_block) or "needs_human"
    return _resp("verify", ok=True, chosen_candidate_id=chosen["id"], confidence=conf, anchors=anchors,
                 enums=enums, needs_human=needs_human, reason=reason, model_used=model_used, cache_key_=ck)


# ---------------------------------------------------------------------------
# 12. 串烧 / 长混剪：音频起音/静音边界 + 原曲 LRC 分段裁切；AI 只判每段候选版本
# ---------------------------------------------------------------------------
def plan_medley_segments(boundaries: Any = None, lrc_lines: Any = None, duration: float = 0.0,
                         opts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """程序化分段（不调用模型）。

    boundaries: [t0, t1, ...] 切点（起音/静音边界检测输出）或 [[start,end],...]；缺省时按原曲 LRC
    的静默间隔（> medley_gap_sec）切段。返回 {source, segments:[{index,start_s,end_s,lrc,has_timestamps,may_drift}]}。
    """
    o = _opts(opts)
    dur = float(duration or 0.0)
    lrc = _norm_lines(lrc_lines)
    if lrc and dur <= 0:
        dur = float(lrc[-1][0]) + 5.0
    ranges: List[Tuple[float, float]] = []
    source = "lrc_gap"
    if isinstance(boundaries, list) and boundaries:
        if all(isinstance(x, (list, tuple)) and len(x) >= 2 for x in boundaries):
            for x in boundaries:
                ranges.append((max(0.0, float(x[0])), float(x[1])))
            source = "onset_silence_pairs"
        else:
            cuts = sorted(set(max(0.0, _safe_float(x)) for x in boundaries if _is_num(x)))
            if not cuts or cuts[0] > 0.5:
                cuts = [0.0] + cuts
            if dur > 0 and (not cuts or cuts[-1] < dur - 0.5):
                cuts.append(dur)
            for i in range(len(cuts) - 1):
                ranges.append((cuts[i], cuts[i + 1]))
            source = "onset_silence_cuts"
    else:
        cuts = [0.0]
        gap = float(o["medley_gap_sec"])
        for i in range(1, len(lrc)):
            if lrc[i][0] - lrc[i - 1][0] > gap:
                cuts.append(round((lrc[i][0] + lrc[i - 1][0]) / 2.0, 2))
        if dur > 0:
            cuts.append(dur)
        elif lrc:
            cuts.append(round(lrc[-1][0] + 5.0, 2))
        for i in range(len(cuts) - 1):
            ranges.append((cuts[i], cuts[i + 1]))
    # 过短段并入后一段（保持顺序）
    min_sec = float(o["medley_min_seg_sec"])
    merged: List[List[float]] = []
    for s, e in ranges:
        if e - s <= 0.1:
            continue
        if merged and (e - s) < min_sec:
            merged[-1][1] = e
        else:
            merged.append([s, e])
    if len(merged) > 1 and (merged[-1][1] - merged[-1][0]) < min_sec:
        merged[-2][1] = merged[-1][1]
        merged.pop()
    segs: List[Dict[str, Any]] = []
    for i, (s, e) in enumerate(merged):
        sl = [[t, tx] for t, tx in lrc if s <= t < e]
        segs.append({"index": i, "start_s": round(s, 2), "end_s": round(e, 2), "lrc": sl,
                     "n_lrc": len(sl), "has_timestamps": bool(sl), "may_drift": not bool(sl)})
    return {"source": source, "duration": round(dur, 2), "segments": segs}


def _stage_align_medley(key: str, item: Dict[str, Any], asr_raw: Any, cands: List[Dict[str, Any]],
                        window: Dict[str, Any], o: Dict[str, Any], adapter: RouterAdapter,
                        route_pre: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """串烧锚点：每段用原曲 LRC 裁切给锚点（有时间戳→line；缺→may_drift），模型只判每段候选。"""
    title = _item_title(item)
    asr = normalize_asr_lines(asr_raw)
    base_parts = cache_key_parts(key, title, "programmatic", "none")
    base_ck = base_parts["cache_key"]
    lrc_lines = window.get("lrc_lines") or item.get("lrc_lines") or []
    segs = window.get("segments")
    if not isinstance(segs, list) or not segs:
        plan = plan_medley_segments(window.get("boundaries"), lrc_lines, _item_duration(item, asr), o)
        segs = plan["segments"]
        seg_source = plan["source"]
    else:
        seg_source = "window.segments"
        segs = [{"index": i, "start_s": _safe_float(s.get("start_s")), "end_s": _safe_float(s.get("end_s")),
                 "lrc": _norm_lines(s.get("lrc") or s.get("lrc_lines") or []), "n_lrc": 0,
                 "has_timestamps": bool(s.get("lrc") or s.get("lrc_lines")), "may_drift": not bool(s.get("lrc") or s.get("lrc_lines"))}
                for i, s in enumerate(segs) if isinstance(s, dict)]
    segs = segs[:int(o["max_medley_segments"])]
    enums: Dict[str, Any] = {"decision": "fallback_programmatic", "anchor_kinds": list(ANCHOR_KINDS),
                             "provenance": {}, "rejections": [], "cache_key_parts": base_parts,
                             "medley": {"source": seg_source, "n_segments": len(segs), "segments": []}}
    if not segs:
        return _resp("align", ok=False, chosen_candidate_id=None, confidence=0.0, anchors=[], enums=enums,
                     needs_human=True, reason="medley_no_segments", model_used=None, cache_key_=base_ck)

    scored_all = rule_score_candidates(cands, item, asr_raw, o)
    briefs = pick_briefs(scored_all, cands, o)
    ids = [c["id"] for c in briefs]
    enums["allowed_candidate_ids"] = ids
    route: Dict[str, Any] = {"ok": False, "reason": "medley_no_model_calls"}
    if any(brief_id for brief_id in ids):
        route = route_pre if (isinstance(route_pre, dict) and route_pre.get("ok")) else \
            _route(adapter, "longmix_judge", o, lang="zh", context_tokens=768)
        enums["router"] = _route_summary(route)

    model_res: Optional[Dict[str, Any]] = None
    model_ok_any = False
    calls = 0
    anchors_acc: List[Dict[str, Any]] = []
    line_cursor = 0
    seg_out: List[Dict[str, Any]] = []
    rejected: List[str] = []
    for seg in segs:
        local_asr = [a for a in asr if seg["start_s"] - 0.5 <= a["t"] <= seg["end_s"] + 0.5]
        sample = sample_asr(local_asr, o["asr_sample_n"])
        seg_item = dict(item)
        seg_rec: Dict[str, Any] = {"index": seg["index"], "start_s": seg["start_s"], "end_s": seg["end_s"],
                                   "n_lrc": len(seg["lrc"]), "has_timestamps": seg["has_timestamps"],
                                   "chosen_candidate_id": None, "confidence": 0.0, "decision": "abstain",
                                   "provenance": "programmatic_rule"}
        model_val = None
        if route.get("ok") and sample and calls < int(o["medley_max_models"]):
            msgs = build_select_messages(seg_item, sample, briefs)
            o_call = dict(o)
            o_call["_max_tokens"] = int(o.get("max_tokens_select") or 96)
            calls += 1
            r = _chat(adapter, "longmix_judge", msgs, SELECT_JSON_SCHEMA, o_call)
            if r.get("ok"):
                model_res = model_res or r
                v = validate_select_output(r.get("content"), ids, len(sample), o)
                if v["ok"]:
                    model_val = v["value"]
                    # 翻译轨不得作为原词版本：有原词候选时拒收该段模型选择
                    _cid = model_val.get("chosen_candidate_id")
                    _cm = next((c for c in cands if c["id"] == _cid), None)
                    if _cm is not None and _cm["translation"] and any(not c["translation"] for c in cands):
                        rejected.append("seg_%d:translation_not_allowed_as_original" % seg["index"])
                        model_val = None
                else:
                    rejected.append("seg_%d:%s" % (seg["index"], v["error"]))
            else:
                rejected.append("seg_%d:chat_failed:%s" % (seg["index"], str(r.get("error") or "")[:60]))
        if model_val is not None and model_val.get("chosen_candidate_id") in ids and \
                model_val.get("confidence", 0.0) >= float(o["select_threshold"]):
            seg_rec.update({"chosen_candidate_id": model_val["chosen_candidate_id"],
                            "confidence": model_val["confidence"], "decision": "model",
                            "provenance": "model"})
            model_ok_any = True
        else:
            # 规则回退：该段 ASR 读音 vs 候选；若段内带原曲 LRC 则优先标题/读音
            seg_scored = rule_score_candidates(cands, item, local_asr, o) if local_asr else \
                rule_score_candidates(cands, item, [[t, tx] for t, tx in seg["lrc"]], o)
            sp = rule_pick(seg_scored, o)
            seg_rec.update({"chosen_candidate_id": sp.get("candidate_id"),
                            "confidence": float(sp.get("confidence") or 0.0),
                            "decision": "fallback_rule" if sp.get("candidate_id") else "abstain",
                            "provenance": "programmatic_rule"})
        # 段内锚点：原曲 LRC 裁切（有时间戳→line；缺→该段 may_drift 标记、后续 verify 处理）
        for t, tx in seg["lrc"]:
            anchors_acc.append({"line_index": line_cursor, "start_s": round(float(t), 2), "kind": "line",
                                "prov": "medley_lrc_slice"})
            line_cursor += 1
        seg_rec["anchors"] = sum(1 for _ in seg["lrc"])
        if not seg["has_timestamps"]:
            seg_rec["may_drift"] = True
        seg_out.append(seg_rec)

    _fill_end_s(anchors_acc, _item_duration(item, asr), o)
    enums["medley"]["segments"] = seg_out
    enums["rejections"] = rejected
    n_anchor = len(anchors_acc)
    has_missing = any(s.get("may_drift") for s in seg_out)
    trusted_ratio = n_anchor / float(max(1, n_anchor)) if n_anchor else 0.0
    model_ratio = (sum(1 for s in seg_out if s["decision"] == "model") / float(len(seg_out))) if seg_out else 0.0
    conf = _clamp(0.35 * (1.0 if n_anchor else 0.0) + 0.4 * model_ratio + 0.25 * (trusted_ratio if n_anchor else 0.0), 0.05, 0.95)
    if has_missing:
        conf = _clamp(conf * 0.85, 0.05, 0.95)
    needs_human = bool(has_missing or n_anchor == 0 or model_ratio < 1.0 or not model_ok_any)
    if model_ok_any and model_res is not None:
        ck, parts = _ck_with_model(key, title, model_res, route)
        model_used = _model_used(model_res, route)
    else:
        ck, parts = base_ck, base_parts
        model_used = None
    enums["cache_key_parts"] = parts
    enums["decision"] = "medley_model" if model_ok_any else "medley_fallback_programmatic"
    enums["provenance"]["align"] = "medley_lrc_slice+model_per_segment" if model_ok_any else "medley_lrc_slice+rule"
    enums["translation"] = "machine_translation" if any(c["translation"] for c in cands) else None
    first_cid = next((s["chosen_candidate_id"] for s in seg_out if s["chosen_candidate_id"]), None)
    reasons = ["segments=%d" % len(seg_out), "lrc_anchors=%d" % n_anchor]
    if has_missing:
        reasons.append("segment_missing_timestamps_may_drift")
    if rejected:
        reasons.append("rejected:" + ",".join(rejected[:4]))
    return _resp("align", ok=True, chosen_candidate_id=first_cid, confidence=conf, anchors=anchors_acc,
                 enums=enums, needs_human=needs_human, reason=";".join(reasons), model_used=model_used,
                 cache_key_=ck)


# ---------------------------------------------------------------------------
# 13. 缓存写入守卫（防切歌竞态 / 旧缓存覆盖）
# ---------------------------------------------------------------------------
class FlowCacheGuard(object):
    """按歌曲 key 维护代际；只有「当前代际 + key/ cache_key 匹配」的结果才允许提交。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._gen: Dict[str, int] = {}
        self._cur: Dict[str, int] = {}
        self._store: Dict[str, Dict[str, Any]] = {}

    def begin(self, key: Any) -> Dict[str, Any]:
        k = song_id_of(key)
        with self._lock:
            g = int(self._gen.get(k, 0)) + 1
            self._gen[k] = g
            self._cur[k] = g
            return {"key": k, "gen": g, "job_id": "%s#%d" % (k, g)}

    def is_current(self, job: Dict[str, Any]) -> bool:
        if not isinstance(job, dict):
            return False
        k = str(job.get("key") or "")
        with self._lock:
            return self._cur.get(k) == job.get("gen")

    def commit(self, job: Dict[str, Any], record: Any, cache_dir: Optional[str] = None,
               write: bool = False) -> Dict[str, Any]:
        if not isinstance(job, dict) or not job.get("key"):
            return {"ok": False, "reason": "bad_job"}
        if not isinstance(record, dict):
            return {"ok": False, "reason": "bad_record"}
        k = str(job["key"])
        if song_id_of(record.get("key")) != k:
            return {"ok": False, "reason": "key_mismatch(song_switched)"}
        with self._lock:
            if self._cur.get(k) != job.get("gen"):
                return {"ok": False, "reason": "stale_job(newer_job_started)"}
        if record.get("lyric_cache_ver") != LYRIC_CACHE_VER:
            return {"ok": False, "reason": "bad_cache_ver"}
        ck = record.get("cache_key")
        if not isinstance(ck, str) or len(ck) != 16:
            return {"ok": False, "reason": "bad_cache_key"}
        items = list(record.get("cache_key_parts") or []) if isinstance(record.get("cache_key_parts"), list) else None
        parts = record.get("cache_key_parts") if isinstance(record.get("cache_key_parts"), dict) else {}
        if parts:
            expect = cache_key(record.get("key"), record.get("title") or (record.get("cache_key_title") or ""),
                               parts.get("model_id"), parts.get("quant"))
            if expect != ck:
                return {"ok": False, "reason": "cache_key_parts_mismatch"}
        path = None
        if write and cache_dir:
            os.makedirs(cache_dir, exist_ok=True)
            path = os.path.join(cache_dir, _safe_key(k) + ".json")
            tmp = path + ".tmp.%d" % int(time.time() * 1000)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(record, f, ensure_ascii=False)
            os.replace(tmp, path)
        with self._lock:
            self._store[k] = dict(record)
        return {"ok": True, "reason": "", "written": bool(write and cache_dir), "path": path}


def should_write_cache(existing: Any, new_record: Any, existing_health: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """低置信不覆盖好缓存 / 写保护 / 旧缓存（不同 cache_key）不被新流程误用覆盖。"""
    if not isinstance(new_record, dict) or new_record.get("lyric_cache_ver") != LYRIC_CACHE_VER or \
            not isinstance(new_record.get("cache_key"), str) or len(new_record["cache_key"]) != 16:
        return {"ok": False, "reason": "new_record_invalid"}
    if isinstance(existing, dict) and existing:
        for k in PROTECTED_MARKERS:
            if existing.get(k):
                return {"ok": False, "reason": "cache_protected:%s" % k}
        same_key = existing.get("lyric_cache_ver") == LYRIC_CACHE_VER and existing.get("cache_key") == new_record.get("cache_key")
        if same_key:
            old_c = _safe_float(existing.get("confidence"), 0.0)
            new_c = _safe_float(new_record.get("confidence"), 0.0)
            if new_c <= old_c + 1e-9:
                return {"ok": False, "reason": "not_better_than_existing(%.3f<=%.3f)" % (new_c, old_c)}
        if isinstance(existing_health, dict) and existing_health.get("healthy"):
            return {"ok": False, "reason": "existing_cache_healthy"}
    return {"ok": True, "reason": ""}


def build_cache_record(key: Any, title: Any, verified: Dict[str, Any]) -> Dict[str, Any]:
    """把 verify 结果整理成缓存记录（只含索引/枚举/provenance，不含歌词正文；不写盘）。"""
    v = verified if isinstance(verified, dict) else {}
    parts = ((v.get("enums") or {}).get("cache_key_parts") or {})
    ck = v.get("cache_key") or cache_key(key, title, parts.get("model_id"), parts.get("quant"))
    return {
        "key": song_id_of(key), "title": title, "lyric_cache_ver": LYRIC_CACHE_VER, "cache_key": ck,
        "cache_key_parts": {"model_id": parts.get("model_id"), "quant": parts.get("quant"),
                            "title_hash": parts.get("title_hash")},
        "chosen_candidate_id": v.get("chosen_candidate_id"), "confidence": v.get("confidence"),
        "anchors": v.get("anchors") or [], "decision": (v.get("enums") or {}).get("decision"),
        "provenance": (v.get("enums") or {}).get("provenance") or {},
        "needs_human": bool(v.get("needs_human")), "reason": v.get("reason") or "",
        "ts": int(time.time()),
    }


# ---------------------------------------------------------------------------
# 14. 对外入口
# ---------------------------------------------------------------------------
def _base_req(req: Any, env: Optional[Dict[str, str]] = None) -> Tuple[Optional[Dict[str, Any]], str]:
    if not isinstance(req, dict):
        return None, "bad_request:not_object"
    extra = sorted(k for k in req.keys() if k not in REQ_FIELDS)
    if extra:
        return None, "bad_request:unknown_fields:%s" % ",".join(extra)
    key = str(req.get("key") or "").strip()
    if not key:
        return None, "bad_request:missing_key"
    stage = str(req.get("stage") or "").strip()
    if stage not in STAGES:
        return None, "bad_request:bad_stage"
    if "strict" in req and req.get("strict") is not True:
        return None, "bad_request:strict_must_be_true"
    if "item" in req and req.get("item") is not None and not isinstance(req.get("item"), dict):
        return None, "bad_request:item_not_object"
    if "window" in req and req.get("window") is not None and not isinstance(req.get("window"), dict):
        return None, "bad_request:window_not_object"
    if "candidates" in req and req.get("candidates") is not None and not isinstance(req.get("candidates"), list):
        return None, "bad_request:candidates_not_list"
    if "asr_lines" in req and req.get("asr_lines") is not None and not isinstance(req.get("asr_lines"), list):
        return None, "bad_request:asr_lines_not_list"
    return req, ""


def _disabled_resp(stage: str, policy: Dict[str, Any], router: Optional[Dict[str, Any]] = None,
                   key: str = "", title: str = "") -> Dict[str, Any]:
    enums = {"decision": "disabled", "fallback": "legacy", "flag": {"env": FLOW_ENV, "raw": policy.get("raw"),
                                                                    "mode": policy.get("mode"), "why": policy.get("why"),
                                                                    "tiers": policy.get("tiers")},
             "anchor_kinds": list(ANCHOR_KINDS), "provenance": {"flow": "disabled_old_path_allowed"}}
    if router is not None:
        enums["router"] = _route_summary(router)
    parts = cache_key_parts(key, title, "programmatic", "none")
    ck = parts["cache_key"]
    enums["cache_key_parts"] = parts
    enums["old_cache"] = "allowed_only_when_flag_off"
    return _resp(stage, ok=False, chosen_candidate_id=None, confidence=0.0, anchors=[], enums=enums,
                 needs_human=False, reason="flow_disabled(%s)" % policy.get("why"), model_used=None, cache_key_=ck)


def run_workflow(req: Any, adapter: Optional[RouterAdapter] = None, env: Optional[Dict[str, str]] = None,
                 opts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """`POST /api/lyrics/workflow` 的 Python 入口（单阶段）。返回严格符合契约 §3 的响应。"""
    r, err = _base_req(req, env)
    if r is None:
        stage = str((req or {}).get("stage") or "") if isinstance(req, dict) else ""
        return _resp(stage, ok=False, enums={"decision": "rejected", "error": err, "anchor_kinds": list(ANCHOR_KINDS)},
                     needs_human=False, reason=err, model_used=None, cache_key_="")
    o = _opts(opts)
    key = str(r["key"]).strip()
    stage = str(r["stage"]).strip()
    item = r.get("item") if isinstance(r.get("item"), dict) else {}
    asr_lines = r.get("asr_lines") or []
    candidates = r.get("candidates") or []
    window = r.get("window") if isinstance(r.get("window"), dict) else {}
    title = _item_title(item)
    adp = get_adapter(adapter)

    policy = flow_policy(env, tier=None)
    route_pre: Optional[Dict[str, Any]] = None
    if policy["mode"] == "tier":
        route_pre = _route(adp, "lyric_select", o, lang="zh", context_tokens=640)
        policy = flow_policy(env, tier=(route_pre.get("tier") if route_pre.get("ok") else None))
    if not policy["enabled"]:
        return _disabled_resp(stage, policy, router=route_pre, key=key, title=title)

    if stage == "plan":
        resp = stage_plan(key, item, asr_lines, candidates, window, o, env=env)
    elif stage == "select":
        resp = stage_select(key, item, asr_lines, candidates, window, o, adp, env=env, route_pre=route_pre)
    elif stage == "align":
        resp = stage_align(key, item, asr_lines, candidates, window, o, adp, env=env, route_pre=route_pre)
    else:
        resp = stage_verify(key, item, asr_lines, candidates, window, o, adapter=adp, env=env)
    # 顶层字段严格收敛到契约 10 字段
    return {k: resp.get(k) for k in RESP_FIELDS}


def run_full(key: str, item: Optional[Dict[str, Any]] = None, asr_lines: Any = None,
             candidates: Any = None, adapter: Optional[RouterAdapter] = None,
             env: Optional[Dict[str, str]] = None, opts: Optional[Dict[str, Any]] = None,
             existing_cache: Any = None, window: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Python 可调用完整流程：plan → select → align → verify（每步都可单独取用）。"""
    base: Dict[str, Any] = {"key": key, "strict": True}
    if item is not None:
        base["item"] = item
    if asr_lines is not None:
        base["asr_lines"] = asr_lines
    if candidates is not None:
        base["candidates"] = candidates
    w = dict(window or {})
    if existing_cache is not None:
        w["existing_cache"] = existing_cache

    plan_req = dict(base, stage="plan")
    if w:
        plan_req["window"] = dict(w)
    plan_r = run_workflow(plan_req, adapter=adapter, env=env, opts=opts)
    if not plan_r.get("ok") and str(plan_r.get("reason") or "").startswith("flow_disabled"):
        return {"ok": False, "final": plan_r, "stages": {"plan": plan_r}}

    sel_req = dict(base, stage="select")
    if w:
        sel_req["window"] = dict(w)
    sel_r = run_workflow(sel_req, adapter=adapter, env=env, opts=opts)

    align_win = dict(w)
    if sel_r.get("chosen_candidate_id"):
        align_win["candidate_id"] = sel_r["chosen_candidate_id"]
    align_req = dict(base, stage="align", window=align_win)
    align_r = run_workflow(align_req, adapter=adapter, env=env, opts=opts)

    ver_win: Dict[str, Any] = {"anchors": align_r.get("anchors") or []}
    if align_r.get("chosen_candidate_id"):
        ver_win["chosen_candidate_id"] = align_r["chosen_candidate_id"]
    if align_r.get("confidence") is not None:
        ver_win["align_confidence"] = align_r["confidence"]
    if sel_r.get("confidence") is not None and sel_r.get("ok"):
        ver_win["selection_confidence"] = sel_r["confidence"]
    if align_r.get("model_used"):
        ver_win["model_used"] = align_r["model_used"]
    if (align_r.get("enums") or {}).get("provenance", {}).get("align"):
        prov_align = align_r["enums"]["provenance"]["align"]
        if isinstance(prov_align, dict) and prov_align.get("model_anchors", 0) > 0:
            ver_win["model_anchors"] = True
    if "existing_cache" in w:
        ver_win["existing_cache"] = w["existing_cache"]
    ver_req = dict(base, stage="verify", window=ver_win)
    ver_r = run_workflow(ver_req, adapter=adapter, env=env, opts=opts)
    return {"ok": bool(ver_r.get("ok")), "final": ver_r,
            "stages": {"plan": plan_r, "select": sel_r, "align": align_r, "verify": ver_r}}


def handle_post(body: Any, adapter: Optional[RouterAdapter] = None,
                env: Optional[Dict[str, str]] = None, opts: Optional[Dict[str, Any]] = None) -> Tuple[int, Dict[str, Any]]:
    """app.py 薄路由入口：body 可为 dict 或原始 JSON 字符串/bytes；返回 (http_status, resp)。"""
    if isinstance(body, (bytes, bytearray)):
        try:
            body = body.decode("utf-8", "replace")
        except Exception:
            return 400, _resp("", ok=False, enums={"decision": "rejected", "error": "bad_body_encoding"},
                             reason="bad_request:decode_failed", cache_key_="")
    if isinstance(body, str):
        try:
            body = json.loads(body or "{}")
        except Exception:
            return 400, _resp("", ok=False, enums={"decision": "rejected", "error": "bad_json"},
                             reason="bad_request:invalid_json", cache_key_="")
    resp = run_workflow(body, adapter=adapter, env=env, opts=opts)
    status = 200 if (resp.get("ok") or "bad_request" not in str(resp.get("reason") or "")) else 400
    return status, resp


def handle_get(query: Any = None, env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """可选 GET（状态/开关）；契约未强制，仅用于诊断。"""
    pol = flow_policy(env, tier=None)
    return {"ok": True, "module": "lyric_flow_w56", "module_version": MODULE_VERSION,
            "lyric_cache_ver": LYRIC_CACHE_VER, "stages": list(STAGES),
            "flag": {"env": FLOW_ENV, "raw": pol["raw"], "mode": pol["mode"], "tiers": pol["tiers"],
                     "enabled_without_tier": pol["enabled"]},
            "router_env": {"BM_W56_ROUTER": str((env or os.environ).get(ROUTER_ENV, "auto")),
                           "BM_W56_ROUTER_MODULE": str((env or os.environ).get(ROUTER_MODULE_ENV, "capability_router"))}}


def status(env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    return handle_get(env=env)
