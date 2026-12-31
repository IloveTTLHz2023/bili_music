# -*- coding: utf-8 -*-
"""新一代歌词引擎独立适配层（W33 · 默认关闭、零外部副作用）。

定位：
    把「读音锚点打轴原型 phon_lyric_engine」+「AI 分级网关 ai_capability_gateway」
    +「LLM 只选候选 id」+「低置信按需人声分离前置 ASR」封装成单一可单测的适配层，
    供 lyric_orchestrator 后续按需挂接。本模块自身绝不写任何文件/缓存、不联网、
    不启动 Whisper/ONNX/LLM/浏览器，只做纯函数编排与建议输出。

安全铁律：
    1. B 站 AI/云字幕（BILIBILI_AI_SOURCES）与 ASR 转写源绝不补句进最终歌词；
       沿用原型逐行 origin_source 溯源与 enforce_output_provenance 双闸门。
    2. low_confidence=True 时 should_apply=False（只进预览，不覆盖任何已有好缓存）。
    3. manual_aligned / confirmed_by_user / lyrics_unreliable / meme_unreliable /
       纯音乐保护等写保护标记（opts['protected']）一律 should_apply=False。
    4. LLM 只允许输出 chosen_candidate_id；一旦夹带词原文或给出非候选 id 立即拒收。
    5. 全部异常/超时降级为 ok=False + status='degraded' + 中文原因，绝不抛出到调用方。

公开接口：
    run_v2(query, audio_path=None, candidates=None, asr_lines=None,
           budget='auto', llm_select=None, vocal_sep=None, opts=None) -> dict
    preview_only(result) -> dict
    status(budget='auto') -> dict
    configure_gateway(gateway) -> None
    build_real_bindings(budget='auto', llm_caller=None, sep_runner=None) -> dict  # W34 真实绑定构造器
"""
from __future__ import annotations

import copy
import inspect
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

# 动态加载只读原型/网关时不写 __pycache__，保护参考目录与生产目录零新增文件
_ORIG_DONT_WRITE_BYTECODE = getattr(sys, "dont_write_bytecode", False)
sys.dont_write_bytecode = True

MODULE_VERSION = "1.0.0"
SWITCH_ENV = "BM_LYRIC_ENGINE_V2"
SWITCH_DEFAULT = 0
ENABLED_SWITCH_VALUES = frozenset({"1", "true", "yes", "on", "enabled"})

# 参考实现只读目录（可用环境变量覆盖，默认定位到本机 W29/W31 产物）
DEFAULT_REF_ROOT = os.environ.get(
    "BM_LYRIC_V2_REF_ROOT",
    r"C:\Users\user\Documents\Trae-CN\temp_20261223_01",
)
PHON_PROTOTYPE_DIR = os.path.join(DEFAULT_REF_ROOT, "wave29_out", "phon_prototype")
GATEWAY_DIR = os.path.join(DEFAULT_REF_ROOT, "wave31_out", "gateway")

# 三档策略（均经 ai_capability_gateway.resolve_budget 解析后取用）
BUDGET_POLICY: Dict[str, Dict[str, Any]] = {
    "eco": {
        "label": "省电",
        "allow_llm": False,
        "allow_vocal_sep": False,
        "only_existing_asr": True,
        "prefer_local_qwen4": False,
        "max_dp_candidates": 8,
        "description": "只用现成 asr_cache + 读音对齐纯 CPU，不分离、不调 LLM",
    },
    "balanced": {
        "label": "标准",
        "allow_llm": True,
        "allow_vocal_sep": True,
        "only_existing_asr": True,
        "prefer_local_qwen4": False,
        "max_dp_candidates": 12,
        "description": "读音对齐 + LLM 选候选 + 低置信按需人声分离",
    },
    "quality": {
        "label": "性能",
        "allow_llm": True,
        "allow_vocal_sep": True,
        "only_existing_asr": True,
        "prefer_local_qwen4": True,
        "max_dp_candidates": 20,
        "description": "本地 Qwen4 选候选 + 人声分离前置 ASR（低置信/显式触发）+ 读音对齐",
    },
}

# 写保护标记（命中任意一项都禁止覆盖已有缓存）
PROTECTED_MARKERS = frozenset({
    "manual_aligned", "confirmed_by_user", "lyrics_unreliable", "meme_unreliable",
    "pure_instrumental", "instrumental", "music_only", "is_pure_instrumental",
    "no_lyrics", "protected", "write_protected", "user_confirmed", "manual",
    "纯音乐保护", "纯音乐", "人工对轴", "用户确认",
})

# LLM 输出中禁止出现的「写词」字段（铁律：绝不排序/写歌词原文）
LLM_FORBIDDEN_TEXT_KEYS = frozenset({
    "selected_lines", "lines", "lyrics", "text", "lrc", "words", "segments", "content",
})

BUDGET_ORDER = ("eco", "balanced", "quality")
GATEWAY_SERVICES = ("LYRIC_TEXT", "ASR", "PHON_ALIGN", "LLM_SELECT", "STEM_SEP")

_TS_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_LATIN_RE = re.compile(r"[A-Za-zÀ-ÿ]")

sys.dont_write_bytecode = _ORIG_DONT_WRITE_BYTECODE

_MODULE_CACHE: Dict[str, Any] = {}
_DEFAULT_GATEWAY: Optional[Any] = None


# ---------------------------------------------------------------------------
# 1. 只读加载参考模块（phon_lyric_engine / ai_capability_gateway）
# ---------------------------------------------------------------------------
def _read_only_import(file_path: str, module_name: str, extra_paths: Sequence[str] = ()) -> Any:
    """以只读方式加载指定 .py，期间禁止生成字节码文件。"""
    import importlib.util

    fp = os.path.abspath(file_path)
    if not os.path.isfile(fp):
        raise FileNotFoundError("参考模块不存在: %s" % fp)
    old_flag = getattr(sys, "dont_write_bytecode", False)
    sys.dont_write_bytecode = True
    added: List[str] = []
    try:
        for p in extra_paths:
            pa = os.path.abspath(p)
            if os.path.isdir(pa) and pa not in sys.path:
                sys.path.insert(0, pa)
                added.append(pa)
        if module_name in _MODULE_CACHE:
            return _MODULE_CACHE[module_name]
        spec = importlib.util.spec_from_file_location(module_name, fp)
        if spec is None or spec.loader is None:
            raise ImportError("无法构造模块加载器: %s" % fp)
        mod = importlib.util.module_from_spec(spec)
        # Python 3.13 的 dataclasses 会在 exec_module 期间回查 sys.modules[cls.__module__]，
        # 因此必须先注册再执行（与标准 importlib 行为一致）。
        sys.modules[module_name] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception:
            sys.modules.pop(module_name, None)
            raise
        _MODULE_CACHE[module_name] = mod
        return mod
    finally:
        for pa in added:
            try:
                sys.path.remove(pa)
            except ValueError:
                pass
        sys.dont_write_bytecode = old_flag


try:
    import paths as _paths
    _PROD_DIR = _paths.project_root()
except Exception:
    _PROD_DIR = os.path.dirname(os.path.abspath(__file__))
_PURE_DEP_DIRS = (
    os.environ.get("BM_LYRIC_V2_PYPINYIN_DIR") or "",
    os.path.join(_PROD_DIR, "sep_env", "Lib", "site-packages"),
    r"C:\Users\user\.pyenv\pyenv-win\versions\3.11.9\Lib\site-packages",
)


def _phon_extra_paths() -> Tuple[str, ...]:
    """pypinyin 缺失时只读借用本机已装纯 Python 包（不安装、不写盘）。"""
    paths = [PHON_PROTOTYPE_DIR]
    try:
        import pypinyin  # noqa: F401
    except ImportError:
        for d in _PURE_DEP_DIRS:
            if d and os.path.isdir(os.path.join(d, "pypinyin")):
                paths.append(d)
                break
    return tuple(paths)


def _load_phonology():
    return _read_only_import(
        os.path.join(PHON_PROTOTYPE_DIR, "phonology_lib.py"),
        "_bm_v2_phonology_lib",
        extra_paths=_phon_extra_paths(),
    )


def _load_phon():
    """加载读音锚点打轴原型（phonology_lib 需 pypinyin；只读借用已装纯 Python 包）。"""
    return _read_only_import(
        os.path.join(PHON_PROTOTYPE_DIR, "phon_lyric_engine.py"),
        "_bm_v2_phon_lyric_engine",
        extra_paths=_phon_extra_paths(),
    )


def _load_gateway():
    """加载 AI 分级能力网关（优先生产目录同目录副本，缺失时回退参考目录 W31 产物）。"""
    local = os.path.join(_PROD_DIR, "ai_capability_gateway.py")
    if os.path.isfile(local):
        try:
            return _read_only_import(local, "_bm_v2_ai_capability_gateway")
        except Exception:
            pass
    return _read_only_import(
        os.path.join(GATEWAY_DIR, "ai_capability_gateway.py"),
        "_bm_v2_ai_capability_gateway",
    )


def _default_gateway():
    """构造纯离线的默认网关（内存画像，不调用 nvidia-smi / socket / 任何推理）。

    模拟当前常见现场：主服务占满显存只剩约 0.8GB、离线；故 auto 落 eco 档，
    重型本地模型被显存闸门排除。生产挂接时可用 configure_gateway() 注入真实 Gateway。
    """
    global _DEFAULT_GATEWAY
    if _DEFAULT_GATEWAY is not None:
        return _DEFAULT_GATEWAY
    gwmod = _load_gateway()
    cfg = {
        "network_probe": {"enabled": False, "force_offline": True, "timeout_s": 0.1,
                          "cache_ttl_s": 300.0, "endpoints": []},
        "hardware": {"command_timeout_s": 0.1, "vram_reserve_mb": 512},
        "local_llm": {"host": "127.0.0.1", "big_port": 8080, "small_port": 8081},
    }
    hw_mock = {
        "cpu_logical": 8, "cpu_name": "offline_profile", "ram_total_mb": 16384,
        "ram_avail_mb": 8192, "has_nvidia": True, "gpu_count": 1,
        "vram_total_mb": 16384, "vram_used_mb": 15580, "vram_free_mb": 804,
        "source": "lyric_engine_v2_offline",
    }
    net_mock = {"enabled": False, "online": False, "forced_offline": True,
                "endpoints": {}, "source": "lyric_engine_v2_offline"}
    _DEFAULT_GATEWAY = gwmod.Gateway(
        config=cfg, env={},
        hw_probe=lambda: dict(hw_mock),
        net_probe=lambda: dict(net_mock),
        probe_overrides={"*": True},
        clock=lambda: 0.0, wall_clock=lambda: 0.0,
    )
    return _DEFAULT_GATEWAY


def configure_gateway(gateway: Any) -> None:
    """注入外部已构造的 ai_capability_gateway.Gateway（供生产挂接/测试注入）。"""
    global _DEFAULT_GATEWAY
    _DEFAULT_GATEWAY = gateway


def _get_gateway(opts: Optional[Dict[str, Any]] = None) -> Any:
    gw = (opts or {}).get("gateway")
    return gw if gw is not None else _default_gateway()


def _json_safe(obj: Any) -> Any:
    """把任意对象递归转成 JSON 可序列化结构（用于返回 stats / status）。"""
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [_json_safe(v) for v in obj]
    try:
        import json
        json.dumps(obj)
        return obj
    except Exception:
        return repr(obj)[:200]


def _switch_enabled(opts: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    """读取模块开关 BM_LYRIC_ENGINE_V2（默认 0=关闭，不影响生产）。"""
    o = opts or {}
    if "enabled" in o and o["enabled"] is not None:
        val = str(o["enabled"])
        return (str(val).strip().lower() in ENABLED_SWITCH_VALUES), val
    val = os.environ.get(SWITCH_ENV, str(SWITCH_DEFAULT))
    return (str(val).strip().lower() in ENABLED_SWITCH_VALUES), val


def _resolve_budget_and_chains(gateway: Any, budget: Any) -> Dict[str, Any]:
    """经网关解析预算档位与服务链；任何异常均安全降级，不抛出。"""
    out: Dict[str, Any] = {
        "requested": str(budget or "auto"),
        "resolved": "eco",
        "chains": {},
        "degraded": False,
        "error": "",
    }
    try:
        resolved = str(gateway.resolve_budget(budget))
        if resolved not in BUDGET_POLICY:
            resolved = "eco"
        out["resolved"] = resolved
        for svc in GATEWAY_SERVICES:
            try:
                out["chains"][svc] = [str(e.id) for e in gateway.resolve_chain(svc, resolved)]
            except Exception:
                out["chains"][svc] = []
    except Exception as e:
        # 网关不可用时不卡死：仍按静态档位继续纯 CPU 对齐，标记网关降级
        req = str(budget or "auto").strip().lower()
        out["resolved"] = req if req in BUDGET_POLICY else "eco"
        out["degraded"] = True
        out["error"] = "网关解析失败已降级: %s" % e.__class__.__name__
    return out


def _policy_for(resolved: str) -> Dict[str, Any]:
    return dict(BUDGET_POLICY.get(resolved, BUDGET_POLICY["eco"]))


# ---------------------------------------------------------------------------
# 2. 写保护 / 候选归一化 / B 站 AI 源硬闸门
# ---------------------------------------------------------------------------
def _detect_protected(opts: Dict[str, Any]) -> List[str]:
    """识别写保护标记（opts['protected'] 支持 bool/str/list/dict）。"""
    hits: List[str] = []
    sources = []
    for key in ("protected", "write_protected", "protected_flags"):
        if key in opts and opts[key] is not None:
            sources.append(opts[key])
    for key in ("existing_cache", "old_cache"):
        v = opts.get(key)
        if isinstance(v, dict):
            sources.append(v)
    for key in ("music_only", "is_pure_instrumental", "pure_instrumental"):
        if opts.get(key):
            hits.append(key)

    def _add(name: str) -> None:
        low = str(name).strip().lower()
        if low and low not in hits and (low in PROTECTED_MARKERS or low.startswith("manual_") or low.startswith("confirmed_")):
            hits.append(low)

    for src in sources:
        if src is True:
            _add("protected")
        elif isinstance(src, str):
            _add(src)
        elif isinstance(src, dict):
            for k, v in src.items():
                if v:
                    _add(str(k))
        elif isinstance(src, (list, tuple, set, frozenset)):
            for item in src:
                if item is True:
                    _add("protected")
                elif isinstance(item, dict):
                    for k, v in item.items():
                        if v:
                            _add(str(k))
                elif item:
                    _add(str(item))
    return hits


def _extract_meta(d: Dict[str, Any]) -> Dict[str, Any]:
    meta = dict(d.get("meta") or {})
    for k in ("ai_sub", "ai_platform_sub", "sub_lan", "ai_type", "source_name",
              "origin_source", "line_source", "prov_source", "origin_is_ai", "match"):
        if k in d and k not in meta:
            meta[k] = d[k]
    return meta


def _normalize_candidate(item: Any, idx: int, eng: Any):
    """把 dict 或 PlainCandidate 归一化为原型 PlainCandidate；返回 (cand, cid, match_score, meta)。"""
    def _mk(text_lines, source, has_time, timed_lines=None, raw_lrc="", match="",
            cid="", duration=0.0, meta=None, lang=""):
        return eng.PlainCandidate(
            text_lines=list(text_lines or []),
            source=str(source or "unknown"),
            has_time=bool(has_time),
            raw_lrc=raw_lrc or "",
            timed_lines=timed_lines if has_time else None,
            match=str(match or ""),
            cid=str(cid or ""),
            duration=float(duration or 0.0),
            meta=dict(meta or {}),
            lang=str(lang or ""),
        )

    if not isinstance(item, dict):
        # 兼容 PlainCandidate（可能来自不同模块实例，逐字段拷贝，避免 isinstance 失败）
        cid = str(getattr(item, "cid", "") or getattr(item, "id", "") or ("cand_%d" % idx))
        meta = dict(getattr(item, "meta", None) or {})
        score = float(getattr(item, "match_score", None) or getattr(item, "score", None) or 0.0)
        has_time = bool(getattr(item, "has_time", False))
        tl = getattr(item, "timed_lines", None) if has_time else None
        cand = _mk(
            getattr(item, "text_lines", None),
            getattr(item, "source", ""),
            has_time,
            timed_lines=tl,
            raw_lrc=getattr(item, "raw_lrc", ""),
            match=getattr(item, "match", ""),
            cid=cid, duration=getattr(item, "duration", 0.0),
            meta=meta, lang=getattr(item, "lang", ""),
        )
        return cand, cand.cid, score, cand.meta

    d = item
    meta = _extract_meta(d)
    cid = str(d.get("cid") or d.get("id") or d.get("match") or ("cand_%d" % idx))
    match = str(d.get("match") or d.get("title") or "")
    duration = float(d.get("duration") or 0.0)
    score = float(d.get("match_score") or d.get("score") or d.get("sim") or 0.0)
    lang = str(d.get("lang") or "")
    source = str(d.get("source") or d.get("source_name") or meta.get("origin_source") or "unknown")
    raw = str(d.get("raw_lrc") or d.get("lrc") or "")

    has_time = bool(d.get("has_time"))
    timed = d.get("timed_lines")
    texts = d.get("text_lines")

    # 兼容 lines: [str] / [[t, str]] / [{'t','text','origin_source'}]
    lines = d.get("lines")
    if lines is not None and texts is None and timed is None:
        parsed_timed, parsed_texts = [], []
        for row in lines:
            if isinstance(row, dict):
                t = row.get("t", row.get("start", row.get("time")))
                txt = row.get("text", row.get("line", ""))
                if t is not None:
                    parsed_timed.append([float(t), str(txt)])
                parsed_texts.append(str(txt))
                o_src = row.get("origin_source") or row.get("line_source")
                if o_src and not meta.get("origin_source"):
                    meta["origin_source"] = o_src
            elif isinstance(row, (list, tuple)) and len(row) >= 2 and row[0] is not None and isinstance(row[0], (int, float)):
                parsed_timed.append([float(row[0]), str(row[1])])
                parsed_texts.append(str(row[1]))
            else:
                parsed_texts.append(str(row))
        texts = parsed_texts
        if parsed_timed and (has_time or d.get("has_time") is None):
            timed = parsed_timed
            has_time = True

    if raw and _TS_RE.search(raw) and not texts and not timed:
        cand = eng.PlainCandidate.from_lrc(
            raw, source=source, match=match, cid=cid, duration=duration, meta=meta,
        )
        return cand, cand.cid, score, cand.meta

    if timed and has_time:
        timed_norm = []
        for x in timed:
            if isinstance(x, (list, tuple)) and len(x) >= 2 and x[0] is not None:
                timed_norm.append([float(x[0]), str(x[1])])
        texts = [x[1] for x in timed_norm]
        cand = _mk(texts, source, True, timed_lines=timed_norm, raw_lrc=raw,
                   match=match, cid=cid, duration=duration, meta=meta, lang=lang)
    else:
        if raw and texts is None:
            texts = [_TS_RE.sub("", ln).strip() for ln in raw.splitlines()]
        if isinstance(texts, str):
            texts = [_TS_RE.sub("", ln).strip() for ln in texts.splitlines()]
        cand = _mk(texts or [], source, False, raw_lrc="", match=match, cid=cid,
                   duration=duration, meta=meta, lang=lang)
    return cand, cand.cid, score, cand.meta


def _is_hard_blocked_candidate(cand: Any, raw_item: Any, eng: Any) -> Optional[str]:
    """B 站 AI/云字幕与 ASR 转写源硬闸门；返回拦截原因或 None。"""
    src = str(cand.source or "").strip()
    meta = cand.meta or {}
    if eng.is_bilibili_ai_source(src, meta=meta, match=cand.match,
                                 source_name=str(meta.get("source_name") or "")):
        return "B站AI/云字幕源硬过滤，禁止补句"
    if src.lower() in eng.ASR_ONLY_SOURCES or eng.is_bilibili_ai_row(raw_item, default_source=src):
        return "ASR/AI转写源仅作读音锚点，禁止作歌词原词"
    o_src = str(meta.get("origin_source") or "").strip()
    if o_src:
        if o_src.lower() in eng.HARD_BLOCKED_PROVENANCE_SOURCES or eng.is_bilibili_ai_source(o_src, meta=meta):
            return "行级溯源命中AI/ASR源"
    return None


# ---------------------------------------------------------------------------
# 3. asr_lines -> 原型 ASR 数据结构
# ---------------------------------------------------------------------------
def _asr_lines_to_data(asr_lines: Any, opts: Dict[str, Any]) -> Dict[str, Any]:
    """把 [[t, text], ...] / [[t, text, end], ...] / {'segments': ...} 转为原型所需词级结构。"""
    raw = asr_lines
    if isinstance(raw, dict):
        raw = raw.get("asr_lines") or raw.get("segments") or raw.get("lines") or []
    rows = list(raw or [])
    segments: List[Dict[str, Any]] = []
    texts_for_lang: List[str] = []
    for r in rows:
        if isinstance(r, dict):
            t = r.get("t", r.get("start", r.get("t0", 0.0)))
            t_end = r.get("end", r.get("t1", r.get("te")))
            txt = str(r.get("text") or r.get("w") or "").strip()
            prob = r.get("p", r.get("avg_logprob"))
        elif isinstance(r, (list, tuple)) and len(r) >= 2:
            t = r[0]
            t_end = r[2] if len(r) >= 3 and isinstance(r[2], (int, float)) else None
            txt = str(r[1] or "").strip()
            prob = None
        else:
            continue
        try:
            t = max(0.0, float(t or 0.0))
        except (TypeError, ValueError):
            continue
        if not txt:
            continue
        texts_for_lang.append(txt)
        if t_end is not None:
            try:
                t_end = max(t + 0.3, float(t_end))
            except (TypeError, ValueError):
                t_end = None
        # 汉字/假名/谚文逐字切词，拉丁按空白切词，保证词级时间戳非空
        if _LATIN_RE.search(txt) and not re.search(r"[\u3040-\u30ff\uac00-\ud7af\u4e00-\u9fff]", txt):
            units = [u for u in re.split(r"\s+", txt) if u]
        else:
            units = [ch for ch in txt if not ch.isspace()]
        if not units:
            continue
        dur = (t_end - t) if t_end is not None else max(1.2, len(txt) * 0.30)
        step = dur / len(units)
        words = []
        for k, u in enumerate(units):
            ws = round(t + k * step, 3)
            we = round(max(ws + 0.06, t + (k + 1) * step - 0.02), 3)
            words.append({"w": u, "s": ws, "e": we, "p": 0.86})
        try:
            avg_lp = float(prob) if prob is not None and float(prob) <= 0 else -0.35
        except (TypeError, ValueError):
            avg_lp = -0.35
        segments.append({
            "start": round(t, 3), "end": round(t + dur, 3),
            "text": txt, "avg_logprob": avg_lp, "no_speech_prob": 0.05, "words": words,
        })
    lang = str(opts.get("asr_lang") or "")
    if not lang and texts_for_lang:
        try:
            pl = _load_phonology()
            lang = str(pl.detect_corpus_lang(texts_for_lang) or "")
        except Exception:
            lang = ""
    return {
        "language": lang,
        "language_probability": float(opts.get("asr_lang_prob") or 0.90),
        "segments": segments,
    }


def _estimate_clip_sec(asr_data: Dict[str, Any], cands: Sequence[Any], opts: Dict[str, Any]) -> float:
    if opts.get("duration") is not None:
        try:
            d = float(opts["duration"])
            if d > 0:
                return d
        except (TypeError, ValueError):
            pass
    end = 0.0
    for s in asr_data.get("segments") or []:
        end = max(end, float(s.get("end") or 0.0))
    for c in cands:
        cd = float(getattr(c, "duration", 0.0) or 0.0)
        if cd > 0:
            end = max(end, cd)
        for tl in (getattr(c, "timed_lines", None) or []) or []:
            if isinstance(tl, (list, tuple)) and len(tl) >= 1 and tl[0] is not None:
                end = max(end, float(tl[0]))
    return max(30.0, round(end + 5.0, 2))


# ---------------------------------------------------------------------------
# 4. LLM 选候选（铁律：只允许 chosen_candidate_id）
# ---------------------------------------------------------------------------
def _call_with_timeout(fn: Callable[..., Any], args: Tuple[Any, ...], timeout_s: float) -> Any:
    """用独立线程等待注入 callable，超时直接放弃（绝不卡死调用方）。"""
    timeout_s = max(0.01, min(60.0, float(timeout_s or 5.0)))
    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(fn, *args)
        return fut.result(timeout=timeout_s)


def _invoke_llm_select(fn: Callable[..., Any], payload: Dict[str, Any], timeout_s: float) -> Any:
    """按签名适配 1 参 (payload) 或 2 参 (query, candidates) 注入函数。"""
    try:
        sig = inspect.signature(fn)
        params = [p for p in sig.parameters.values()
                  if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
        required = [p for p in params if p.default is inspect.Parameter.empty]
        if len(required) >= 2:
            return _call_with_timeout(
                fn, (payload["query"], payload["candidates"], payload.get("asr_lines") or []), timeout_s,
            )
    except (TypeError, ValueError):
        pass
    return _call_with_timeout(fn, (payload,), timeout_s)


def _validate_llm_choice(raw: Any, allowed_ids: Sequence[str]) -> Tuple[Optional[str], str]:
    """严格校验 LLM 输出：只认候选 id；夹带歌词原文或未知 id 一律拒收。"""
    allowed = set(str(x) for x in allowed_ids)
    if isinstance(raw, dict):
        # 越权检查：只要携带任何非空写词/排序字段，立即拒绝
        for k in LLM_FORBIDDEN_TEXT_KEYS:
            v = raw.get(k)
            if v not in (None, "", [], {}):
                return None, "LLM越权输出歌词/排序字段 %r，按铁律拒收" % k
        chosen = raw.get("chosen_candidate_id")
        if chosen is None:
            return None, "LLM未输出 chosen_candidate_id"
        chosen = str(chosen).strip()
        if chosen not in allowed:
            return None, "LLM给出的 chosen_candidate_id=%r 不在合法候选集合内" % chosen[:60]
        return chosen, ""
    if isinstance(raw, str):
        chosen = raw.strip()
        if chosen in allowed:
            return chosen, ""
        return None, "LLM输出非候选id文本（疑似直接写词），已拒收"
    return None, "LLM返回类型非法(%s)，已拒收" % type(raw).__name__


def _parse_vocal_result(raw: Any) -> Tuple[Optional[Any], str]:
    """解析注入的人声分离 callable 输出，抽取出可用于打轴的 asr_lines。"""
    if raw is None:
        return None, "vocal_sep 返回空"
    if isinstance(raw, dict):
        if raw.get("ok") is False:
            return None, str(raw.get("error") or "vocal_sep 标记失败")
        for k in ("asr_lines", "segments", "lines"):
            if raw.get(k):
                return raw[k], ""
        return None, "vocal_sep 返回字典缺少 asr_lines/segments"
    if isinstance(raw, (list, tuple)):
        return list(raw), ""
    return None, "vocal_sep 返回类型非法(%s)" % type(raw).__name__


# ---------------------------------------------------------------------------
# 5. 打轴与置信度
# ---------------------------------------------------------------------------
def _run_align(eng: Any, cands: Sequence[Any], asr_data: Dict[str, Any],
               clip_sec: float, query: str, max_dp_candidates: int) -> Dict[str, Any]:
    """调用原型 align_song 并执行最终逐行溯源硬闸门。"""
    r = eng.align_song(
        list(cands), asr_data, clip_sec=clip_sec,
        video_meta={"title": query, "duration": clip_sec},
        max_dp_candidates=int(max_dp_candidates or 12),
    )
    lines = r.get("lines") or []
    prov = r.get("provenance") or []
    clean_lines, clean_prov, blocked = eng.enforce_output_provenance(lines, prov)
    return {
        "raw": r,
        "lines": [[round(float(x[0]), 2), str(x[1])] for x in clean_lines],
        "provenance": clean_prov,
        "blocked": blocked,
        "best": r.get("best_result") or {},
        "excluded_ai": r.get("excluded_bilibili_ai_candidates") or [],
    }


def _confidence_of(al: Dict[str, Any], clip_sec: float, threshold: float) -> Tuple[float, bool, List[float]]:
    """由读音锚点质量与输出覆盖度计算置信度与 low_confidence 标志。"""
    best = al.get("best") or {}
    lines = al.get("lines") or []
    mean_sim = float(best.get("mean_anchor_sim") or 0.0)
    n_anchor = int(best.get("n_anchors") or 0)
    n_strong = int(best.get("n_strong_anchors") or 0)
    n_cand = max(1, int(best.get("n_cand_lines") or len(lines)))
    expect = min(n_cand, max(6, int(clip_sec / 4.0)))
    strong_ratio = min(1.0, n_strong / max(4.0, expect * 0.45))
    cover = min(1.0, len(lines) / max(4.0, expect * 0.5))
    conf = 0.55 * mean_sim + 0.25 * strong_ratio + 0.20 * cover
    conf = max(0.0, min(1.0, round(conf, 4)))

    sim_by_idx = {}
    for a in (best.get("anchors") or []):
        try:
            sim_by_idx[int(a.get("cand_idx"))] = float(a.get("sim") or 0.0)
        except (TypeError, ValueError):
            pass
    line_confs = []
    for i, _ln in enumerate(lines):
        p = (al.get("provenance") or [])
        ci = p[i].get("origin_idx") if i < len(p) and isinstance(p[i], dict) else None
        c = sim_by_idx.get(ci, min(0.72, 0.35 + 0.5 * mean_sim)) if ci is not None else min(0.72, 0.35 + 0.5 * mean_sim)
        line_confs.append(round(max(0.05, min(1.0, float(c))), 4))

    low = bool(best.get("low_confidence") or best.get("hard_incompatible_reason")
               or conf < threshold or len(lines) < 4 or n_anchor < 4)
    if low:
        conf = min(conf, 0.45)
        line_confs = [min(c, 0.45) for c in line_confs]
    return conf, low, line_confs


def _empty_result(budget_requested: Any, budget_info: Dict[str, Any],
                  status: str, reason: str, stats: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {
        "ok": False,
        "status": status,
        "budget": budget_info.get("resolved", "eco"),
        "budget_requested": str(budget_requested or "auto"),
        "lines": [],
        "origin_sources": [],
        "confidence": 0.0,
        "low_confidence": True,
        "should_apply": False,
        "reason": reason,
        "used_vocal_sep": False,
        "used_llm": False,
        "stats": _json_safe(stats or {}),
    }


# ---------------------------------------------------------------------------
# 6. 主入口 run_v2
# ---------------------------------------------------------------------------
def run_v2(query: Any, audio_path: Optional[str] = None, candidates: Optional[Iterable[Any]] = None,
           asr_lines: Optional[Any] = None, budget: str = "auto",
           llm_select: Optional[Callable[..., Any]] = None,
           vocal_sep: Optional[Callable[..., Any]] = None,
           opts: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """新一代歌词引擎适配主入口（纯函数，零外部副作用，绝不抛出异常）。

    参数：
        query: 识别对象（建议传分 P / 当前曲目名，由调用方保证）。
        audio_path: 可选音频路径；仅透传给注入的 vocal_sep，绝不在此自动跑 GPU/Whisper。
        candidates: PlainCandidate 或 dict 列表；dict 支持 text_lines / lines / timed_lines / raw_lrc，
                    以及 source / match / cid / id / duration / meta / ai_sub 等字段。
        asr_lines: 已有读音锚点 ASR 结果 [[t, text], ...] 或 [[t, text, end], ...]；
                   若缺则不自动跑 ASR，直接返回 degraded。
        budget: auto / eco / balanced / quality，经 ai_capability_gateway 解析。
        llm_select: 可注入 callable，只允许返回 {'chosen_candidate_id': <候选id>} 或候选 id 字符串。
        vocal_sep: 可注入 callable，低置信按需调用，返回 {'asr_lines': ...} 或 [[t, text], ...]。
        opts: protected / duration / asr_lang / apply_confidence_threshold / gateway /
              call_timeout_s / vocal_timeout_s / weak_ai_candidates / enabled 等。
    """
    o = dict(opts or {})
    q = str(query or "").strip()
    t0 = time.monotonic()
    stats: Dict[str, Any] = {
        "query": q, "budget_requested": str(budget or "auto"),
        "n_candidates_input": 0, "n_candidates_valid": 0, "n_asr_lines": 0,
        "excluded_ai_candidates": [], "excluded_ai_count": 0,
        "llm_attempted": False, "llm_rejected": False, "llm_reject_reason": "",
        "llm_chosen_candidate_id": "", "vocal_sep_attempted": False,
        "vocal_sep_ran": False, "vocal_sep_adopted": False,
        "vocal_sep_trigger": "", "vocal_sep_error": "",
        "protected_markers": _detect_protected(o),
        "apply_threshold": float(o.get("apply_confidence_threshold") or 0.62),
    }
    try:
        switch_on, switch_val = _switch_enabled(o)
        stats["switch_env"] = SWITCH_ENV
        stats["switch_value"] = switch_val
        stats["switch_enabled"] = switch_on

        gw = _get_gateway(o)
        budget_info = _resolve_budget_and_chains(gw, budget)
        stats["budget_resolved"] = budget_info["resolved"]
        stats["gateway_chains"] = budget_info["chains"]
        stats["gateway_degraded"] = budget_info["degraded"]
        if budget_info["error"]:
            stats["gateway_error"] = budget_info["error"]
        policy = _policy_for(budget_info["resolved"])
        stats["policy"] = {
            "label": policy["label"], "allow_llm": policy["allow_llm"],
            "allow_vocal_sep": policy["allow_vocal_sep"],
            "prefer_local_qwen4": policy["prefer_local_qwen4"],
            "description": policy["description"],
        }

        # 先检查 ASR 锚点：缺失时绝不自动跑 GPU/Whisper/联网，直接 degraded
        if not asr_lines:
            msg = ("缺少读音锚点 ASR：本适配层不自动运行 GPU/Whisper；"
                   "请由调用方按网关预算（%s）提供 asr_lines 或在外部链路上先跑 ASR" % budget_info["resolved"])
            return _empty_result(budget, budget_info, "degraded", msg, stats)

        eng = _load_phon()
        all_items = list(candidates or []) + list(o.get("weak_ai_candidates") or [])
        stats["n_candidates_input"] = len(all_items)
        valid: List[Any] = []
        id_by_cid: Dict[str, str] = {}
        score_by_cid: Dict[str, float] = {}
        briefs: List[Dict[str, Any]] = []
        excluded: List[Dict[str, Any]] = []

        for idx, item in enumerate(all_items):
            try:
                cand, cid, score, meta = _normalize_candidate(item, idx, eng)
                block = _is_hard_blocked_candidate(cand, item, eng)
                if block:
                    excluded.append({"source": cand.source, "cid": cid, "reason": block})
                    continue
                if len(cand.text_lines) < 3:
                    excluded.append({"source": cand.source, "cid": cid, "reason": "合法唱词少于3行"})
                    continue
                if cid in id_by_cid:
                    continue
                id_by_cid[cid] = cid
                score_by_cid[cid] = score
                valid.append(cand)
                briefs.append({
                    "cid": cid, "source": cand.source, "match": cand.match,
                    "score": score, "has_time": bool(cand.has_time),
                    "n_lines": len(cand.text_lines), "sample": list(cand.text_lines[:3]),
                })
            except Exception as e:
                excluded.append({"source": "", "cid": "", "reason": "候选解析异常: %s" % e.__class__.__name__})

        stats["excluded_ai_candidates"] = _json_safe(excluded)
        stats["excluded_ai_count"] = sum(
            1 for x in excluded
            if "硬过滤" in x["reason"] or "AI" in x["reason"] or "ASR" in x["reason"]
        )
        stats["n_candidates_valid"] = len(valid)
        if not valid:
            return _empty_result(budget, budget_info, "degraded",
                                 "无合法非 B站AI 歌词候选（AI/ASR 源禁止补句）", stats)

        asr_data = _asr_lines_to_data(asr_lines, o)
        stats["n_asr_lines"] = len(asr_data.get("segments") or [])
        if not asr_data.get("segments"):
            return _empty_result(budget, budget_info, "degraded", "asr_lines 无有效读音片段", stats)
        clip_sec = _estimate_clip_sec(asr_data, valid, o)
        stats["duration_sec"] = clip_sec

        threshold = stats["apply_threshold"]
        active_cands = list(valid)

        # LLM 只在允许档位、未写保护、注入 callable 时参与「选候选 id」
        if policy["allow_llm"] and callable(llm_select) and not stats["protected_markers"] and not budget_info["degraded"]:
            stats["llm_attempted"] = True
            llm_chain = budget_info["chains"].get("LLM_SELECT") or []
            payload = {
                "query": q,
                "budget": budget_info["resolved"],
                "preferred_provider": "local_qwen4" if policy["prefer_local_qwen4"] else "auto",
                "gateway_llm_chain": llm_chain,
                "allowed_ids": [b["cid"] for b in briefs],
                "candidates": copy.deepcopy(briefs),
                "asr_lines": _json_safe(list(asr_lines)[:40] if isinstance(asr_lines, (list, tuple)) else asr_lines),
                "rule": "只输出 {'chosen_candidate_id': <候选id>}；严禁排序或写歌词原文",
            }
            try:
                raw_choice = _invoke_llm_select(llm_select, payload, float(o.get("call_timeout_s") or 8.0))
                chosen, reject = _validate_llm_choice(raw_choice, [b["cid"] for b in briefs])
                if reject:
                    stats["llm_rejected"] = True
                    stats["llm_reject_reason"] = reject
                elif chosen:
                    stats["llm_chosen_candidate_id"] = chosen
                    active_cands = [c for c in valid if c.cid == chosen]
            except FutureTimeout:
                stats["llm_rejected"] = True
                stats["llm_reject_reason"] = "LLM 选候选超时，已降级为本地读音对齐"
            except Exception as e:
                stats["llm_rejected"] = True
                stats["llm_reject_reason"] = "LLM 调用异常已降级: %s" % e.__class__.__name__
        else:
            if policy["allow_llm"] and not callable(llm_select):
                stats["llm_skipped_reason"] = "未注入 llm_select（零外部副作用）"
            elif not policy["allow_llm"]:
                stats["llm_skipped_reason"] = "当前预算档位 %s 不允许调用 LLM" % budget_info["resolved"]
            elif stats["protected_markers"]:
                stats["llm_skipped_reason"] = "写保护命中，仅生成预览不消耗外部 AI"
            elif budget_info["degraded"]:
                stats["llm_skipped_reason"] = "网关降级，跳过 LLM"

        used_llm = bool(stats["llm_chosen_candidate_id"])
        al = _run_align(eng, active_cands, asr_data, clip_sec, q, policy["max_dp_candidates"])
        conf, low, line_confs = _confidence_of(al, clip_sec, threshold)
        best = al.get("best") or {}
        stats.update({
            "strategy": best.get("strategy_key"),
            "strategy_used": best.get("strategy_used"),
            "cand_source": best.get("cand_source"),
            "cand_match": best.get("cand_match"),
            "cand_cid": best.get("cand_cid"),
            "n_anchors": best.get("n_anchors"),
            "n_strong_anchors": best.get("n_strong_anchors"),
            "mean_anchor_sim": best.get("mean_anchor_sim"),
            "time_spread": best.get("time_spread"),
            "n_lines": len(al["lines"]),
            "line_confidences": line_confs,
            "blocked_provenance": _json_safe(al.get("blocked") or []),
            "hard_incompatible_reason": best.get("hard_incompatible_reason"),
        })

        # 低置信按需人声分离前置 ASR（依据 W31 7首基准：仅 1/7 提升，不每首都分离）
        used_vocal_sep = False
        sep_trigger = ""
        if (policy["allow_vocal_sep"] and callable(vocal_sep) and audio_path
                and not stats["protected_markers"] and not al["blocked"]):
            force_sep = bool(o.get("force_vocal_sep"))
            if low or (policy["prefer_local_qwen4"] and force_sep):
                sep_trigger = "explicit_force" if force_sep else "low_confidence"
                stats["vocal_sep_trigger"] = sep_trigger
                stats["vocal_sep_attempted"] = True
                stats["vocal_sep_ran"] = True
                try:
                    sep_payload = {
                        "query": q, "audio_path": audio_path, "budget": budget_info["resolved"],
                        "trigger": sep_trigger, "confidence": conf,
                        "gateway_sep_chain": budget_info["chains"].get("STEM_SEP") or [],
                    }
                    if len(inspect.signature(vocal_sep).parameters) >= 2:
                        sep_raw = _call_with_timeout(
                            vocal_sep, (sep_payload, asr_data), float(o.get("vocal_timeout_s") or 20.0),
                        )
                    else:
                        sep_raw = _call_with_timeout(vocal_sep, (sep_payload,), float(o.get("vocal_timeout_s") or 20.0))
                    new_asr, perr = _parse_vocal_result(sep_raw)
                    if perr:
                        stats["vocal_sep_error"] = perr
                    else:
                        new_data = _asr_lines_to_data(new_asr, o)
                        if new_data.get("segments"):
                            al2 = _run_align(eng, active_cands, new_data, clip_sec, q, policy["max_dp_candidates"])
                            conf2, low2, lconfs2 = _confidence_of(al2, clip_sec, threshold)
                            better = (not low2 and (low or conf2 > conf + 0.03 or len(al2["lines"]) > len(al["lines"])))
                            if better:
                                al, conf, low, line_confs = al2, conf2, low2, lconfs2
                                stats.update({
                                    "strategy": al2["best"].get("strategy_key"),
                                    "strategy_used": al2["best"].get("strategy_used"),
                                    "n_anchors": al2["best"].get("n_anchors"),
                                    "n_strong_anchors": al2["best"].get("n_strong_anchors"),
                                    "mean_anchor_sim": al2["best"].get("mean_anchor_sim"),
                                    "n_lines": len(al2["lines"]),
                                    "line_confidences": line_confs,
                                    "blocked_provenance": _json_safe(al2.get("blocked") or []),
                                })
                                used_vocal_sep = True
                                stats["vocal_sep_adopted"] = True
                            else:
                                stats["vocal_sep_error"] = "分离后结果未优于原混音，保留原结果"
                except FutureTimeout:
                    stats["vocal_sep_error"] = "人声分离前置 ASR 超时，已回退原结果"
                except Exception as e:
                    stats["vocal_sep_error"] = "人声分离异常已回退: %s" % e.__class__.__name__

        lines = al["lines"]
        origin_sources = [
            str((al["provenance"][i] or {}).get("origin_source") or "")
            for i in range(len(lines))
        ]
        # 最终再过一次硬闸门：任何非合法来源绝不出现在输出
        clean_lines, clean_prov, blocked_final = eng.enforce_output_provenance(lines, al["provenance"])
        lines = [[round(float(x[0]), 2), str(x[1])] for x in clean_lines]
        origin_sources = [str((p or {}).get("origin_source") or "") for p in clean_prov]
        if len(lines) != len(line_confs):
            line_confs = line_confs[:len(lines)] + [min(0.45, conf)] * max(0, len(lines) - len(line_confs))
        stats["line_confidences"] = line_confs
        stats["n_lines"] = len(lines)
        stats["origin_sources"] = origin_sources
        if blocked_final:
            stats["blocked_provenance"] = _json_safe((al.get("blocked") or []) + blocked_final)
        stats["used_vocal_sep"] = used_vocal_sep
        stats["used_llm"] = used_llm
        stats["low_confidence"] = bool(low)
        stats["confidence"] = conf
        stats["elapsed_ms"] = int((time.monotonic() - t0) * 1000)

        protected = stats["protected_markers"]
        # 已有时间轴缓存的保守策略（W37）：旧缓存存在且行数>=3 时，新引擎默认只进预览待确认，绝不自动覆盖；
        # 避免「原本正确的旧缓存被新结果洗坏」风险，旧缓存明显更差时由用户看对比后手动采用。
        existing = o.get("existing_cache")
        existing_lines = existing.get("lines") if isinstance(existing, dict) else None
        existing_kept = bool(
            isinstance(existing, dict) and existing.get("exists")
            and isinstance(existing_lines, list) and len(existing_lines) >= 3
        )
        stats["existing_cache_kept"] = existing_kept
        if existing_kept:
            stats["existing_cache_lines"] = len(existing_lines)
        reasons: List[str] = []
        if protected:
            reasons.append("写保护标记[%s]禁止覆盖" % ",".join(protected))
        if existing_kept:
            reasons.append("已有时间轴缓存(%d句)，默认只进预览待确认，不自动覆盖" % len(existing_lines))
        if low:
            reasons.append("低置信只进预览不覆盖(置信度%.3f<%.2f)" % (conf, threshold))
        if not switch_on:
            reasons.append("开关 %s 默认关闭(%s)，不应用" % (SWITCH_ENV, switch_val))
        if not lines:
            reasons.append("无可用合法歌词行")
        if stats["llm_rejected"]:
            reasons.append(stats["llm_reject_reason"])
        if stats["vocal_sep_error"]:
            reasons.append(stats["vocal_sep_error"])
        should_apply = bool(lines and not low and not protected and switch_on and not budget_info["degraded"]
                            and not existing_kept)
        if not reasons:
            reasons.append("高置信(%s)且无写保护，可进入采用确认流程" % policy["label"])
        reason = "；".join(reasons)

        return {
            "ok": True,
            "status": "ok",
            "budget": budget_info["resolved"],
            "budget_requested": str(budget or "auto"),
            "lines": lines,
            "origin_sources": origin_sources,
            "confidence": conf,
            "low_confidence": bool(low),
            "should_apply": should_apply,
            "reason": reason,
            "used_vocal_sep": used_vocal_sep,
            "used_llm": used_llm,
            "stats": _json_safe(stats),
        }
    except Exception as e:
        stats["fatal_error"] = "%s: %s" % (e.__class__.__name__, str(e)[:200])
        budget_info = {"resolved": stats.get("budget_resolved", "eco")}
        return _empty_result(budget, budget_info, "degraded",
                             "新歌词引擎异常已降级，请回退旧链路: %s" % stats["fatal_error"], stats)


# ---------------------------------------------------------------------------
# 7. 预览裁切与状态
# ---------------------------------------------------------------------------
def preview_only(result: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把 run_v2 结果裁成前端预览格式（始终 should_apply=False，附来源与置信说明）。"""
    r = result if isinstance(result, dict) else {}
    st = r.get("stats") if isinstance(r.get("stats"), dict) else {}
    lines = r.get("lines") if isinstance(r.get("lines"), list) else []
    sources = r.get("origin_sources") if isinstance(r.get("origin_sources"), list) else []
    conf = float(r.get("confidence") or 0.0)
    low = bool(r.get("low_confidence", True))
    src_counts: Dict[str, int] = {}
    for s in sources:
        k = str(s or "未知来源")
        src_counts[k] = src_counts.get(k, 0) + 1
    src_desc = "、".join("%s×%d" % (k, v) for k, v in src_counts.items()) or "无合法来源"
    note = ("预览结果：来源 %s；置信度 %.3f；%s" % (
        src_desc, conf,
        "低置信/写保护/开关关闭，仅预览不覆盖缓存" if low or st.get("protected_markers") or not st.get("switch_enabled")
        else "高置信待用户确认采用",
    ))
    reason = str(r.get("reason") or "")
    preview_stats = {
        "n_lines": len(lines),
        "cand_source": st.get("cand_source"),
        "cand_match": st.get("cand_match"),
        "strategy_used": st.get("strategy_used"),
        "excluded_ai_count": st.get("excluded_ai_count", 0),
        "protected_markers": st.get("protected_markers", []),
        "apply_threshold": st.get("apply_threshold", 0.62),
        "source_summary": src_counts,
        "used_llm": bool(r.get("used_llm")),
        "used_vocal_sep": bool(r.get("used_vocal_sep")),
        "policy": st.get("policy"),
    }
    return {
        "ok": bool(r.get("ok")),
        "status": r.get("status") or "degraded",
        "preview": True,
        "budget": r.get("budget") or "eco",
        "lines": lines,
        "origin_sources": sources,
        "confidence": conf,
        "low_confidence": low,
        "should_apply": False,
        "reason": reason,
        "preview_note": note,
        "used_vocal_sep": bool(r.get("used_vocal_sep")),
        "used_llm": bool(r.get("used_llm")),
        "stats": _json_safe(preview_stats),
    }


def status(budget: str = "auto") -> Dict[str, Any]:
    """返回模块开关 BM_LYRIC_ENGINE_V2（默认 0=关闭）与当前网关解析档位。"""
    switch_on, switch_val = _switch_enabled()
    out: Dict[str, Any] = {
        "module": "lyric_engine_v2",
        "version": MODULE_VERSION,
        "switch_env": SWITCH_ENV,
        "switch_default": SWITCH_DEFAULT,
        "switch_value": switch_val,
        "enabled": switch_on,
        "budget_requested": str(budget or "auto"),
        "budget_resolved": "eco",
        "gateway_ok": False,
        "gateway_chains": {},
        "budget_policy": _json_safe(BUDGET_POLICY),
        "error": "",
    }
    try:
        info = _resolve_budget_and_chains(_get_gateway(), budget)
        out["budget_resolved"] = info["resolved"]
        out["gateway_ok"] = not info["degraded"]
        out["gateway_chains"] = info["chains"]
        out["error"] = info["error"]
    except Exception as e:
        out["error"] = "网关状态读取失败: %s" % e.__class__.__name__
    return _json_safe(out)


# ---------------------------------------------------------------------------
# 8. 真实绑定构造器（W34）：OpenAI 兼容 LLM 只选候选 id + 沙盒人声分离
#    本段新增函数默认不被 run_v2 自动调用；只有挂接方显式 build_real_bindings() 并注入才会生效。
# ---------------------------------------------------------------------------
LLM_CONFIG_ENV = "BM_LLM_CONFIG"
LLM_CONFIG_FILENAME = "lyric_v2_llm.json"
LLM_DEFAULT_TIMEOUT_S = 8.0
SEP_SANDBOX_ENV = "BM_LYRIC_V2_SANDBOX"
SEP_DEFAULT_TIMEOUT_S = 240.0
VOCAL_FIRST_SUBDIR = os.path.join("wave31_out", "vocal_first")

# 在线服务默认端点：仅当对应 API Key 环境变量存在且未显式给出 base_url/model 时启用
_ONLINE_LLM_PRESETS = (
    ("siliconflow", ("SILICONFLOW_API_KEY", "SF_API_KEY"),
     "https://api.siliconflow.cn/v1", "Qwen/Qwen2.5-7B-Instruct"),
    ("openrouter", ("OPENROUTER_API_KEY",),
     "https://openrouter.ai/api/v1", "openai/gpt-4o-mini"),
    ("groq", ("GROQ_API_KEY",),
     "https://api.groq.com/openai/v1", "llama-3.1-8b-instant"),
    # W39: 接入用户已配置的在线模型（Key 走环境变量，未设则回退到其它可用预设）
    ("deepseek", ("DEEPSEEK_API_KEY", "BM_LLM_API_KEY"),
     "https://api.deepseek.com", "deepseek-flash"),
    ("ling", ("LING_API_KEY",),
     "https://api.ant-ling.com/v1", "Ling-3.3-flash"),
)


def _read_json_dict(path: str) -> Dict[str, Any]:
    """只读加载 JSON 字典；文件缺失/损坏一律返回空字典。"""
    try:
        if path and os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
    except Exception:
        pass
    return {}


def _resolve_llm_endpoint(config: Optional[Dict[str, Any]] = None,
                          env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """解析 OpenAI 兼容端点配置（纯只读）。

    优先级：内置默认 < 独立配置文件 < 环境变量 < 显式 config。
    配置文件：环境变量 BM_LLM_CONFIG 指定路径，否则 <生产目录>/lyric_v2_llm.json（存在才读）。
    环境变量：BM_LLM_BASE_URL / BM_LLM_API_KEY / BM_LLM_MODEL / BM_LLM_TIMEOUT_S / BM_LLM_ENABLED，
              并兼容 OPENAI_BASE_URL / OPENAI_API_BASE / OPENAI_API_KEY / OPENAI_MODEL；
              未给 base_url/model 时，若本机已配 SILICONFLOW_API_KEY / SF_API_KEY /
              OPENROUTER_API_KEY / GROQ_API_KEY，则回退到对应在线预设端点。
    说明：返回 dict 含 api_key 仅供内部 HTTP 调用使用；build_real_bindings 返回值与 meta 不外泄 key。
    """
    e = dict(os.environ if env is None else env)
    cfg_path = str(e.get(LLM_CONFIG_ENV) or "").strip() or os.path.join(_PROD_DIR, LLM_CONFIG_FILENAME)
    merged: Dict[str, Any] = {}
    file_cfg = _read_json_dict(cfg_path)
    for k in ("enabled", "provider", "base_url", "api_key", "model", "timeout_s"):
        if k in file_cfg:
            merged[k] = file_cfg[k]
    for field, names in (
        ("base_url", ("BM_LLM_BASE_URL", "OPENAI_BASE_URL", "OPENAI_API_BASE")),
        ("api_key", ("BM_LLM_API_KEY", "OPENAI_API_KEY")),
        ("model", ("BM_LLM_MODEL", "OPENAI_MODEL")),
        ("timeout_s", ("BM_LLM_TIMEOUT_S",)),
    ):
        for n in names:
            v = str(e.get(n) or "").strip()
            if v:
                merged[field] = v
                break
    if str(e.get("BM_LLM_ENABLED") or "").strip() != "":
        merged["enabled"] = str(e.get("BM_LLM_ENABLED")).strip().lower() in ENABLED_SWITCH_VALUES
    if isinstance(config, dict):
        for k in ("enabled", "provider", "base_url", "api_key", "model", "timeout_s"):
            if config.get(k) is not None:
                merged[k] = config[k]

    preset_name = str(merged.get("provider") or "").strip().lower()
    api_key = str(merged.get("api_key") or "").strip()
    base_url = str(merged.get("base_url") or "").strip()
    model = str(merged.get("model") or "").strip()
    key_source = "config" if api_key else "none"
    if not base_url and preset_name:
        for name, _env_names, p_base, p_model in _ONLINE_LLM_PRESETS:
            if name == preset_name:
                base_url = p_base
                model = model or p_model
                break
    if not api_key:
        for name, env_names, p_base, p_model in _ONLINE_LLM_PRESETS:
            if preset_name and name != preset_name:
                continue
            for n in env_names:
                v = str(e.get(n) or "").strip()
                if v:
                    api_key = v
                    key_source = "env:%s" % n
                    base_url = base_url or p_base
                    model = model or p_model
                    break
            if api_key:
                break

    enabled = merged.get("enabled", True)
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() in ENABLED_SWITCH_VALUES
    enabled = bool(enabled)
    try:
        timeout_s = float(merged.get("timeout_s") or LLM_DEFAULT_TIMEOUT_S)
    except (TypeError, ValueError):
        timeout_s = LLM_DEFAULT_TIMEOUT_S
    timeout_s = max(0.2, min(60.0, timeout_s))

    base_url = base_url.rstrip("/")
    if base_url.endswith("/chat/completions"):
        endpoint = base_url
    elif base_url:
        endpoint = base_url + "/chat/completions"
    else:
        endpoint = ""
    # 本地端点（127.0.0.1 / localhost）不强制要求 key；在线端点必须同时有 base_url、model 与 key
    is_local = bool(re.search(r"^https?://(127\.0\.0\.1|localhost|\[::1\])(?::\d+)?(/|$)", base_url))
    configured = bool(enabled and endpoint and model and (api_key or is_local))
    return {
        "enabled": enabled,
        "configured": configured,
        "base_url": base_url,
        "endpoint": endpoint,
        "api_key": api_key,
        "key_source": key_source,
        "model": model,
        "timeout_s": timeout_s,
        "is_local": is_local,
        "config_file": cfg_path,
    }


def _default_llm_http_caller(endpoint: Dict[str, Any], body: Dict[str, Any],
                             timeout_s: float) -> Dict[str, Any]:
    """默认 OpenAI 兼容 /chat/completions 调用（仅标准库 urllib；异常交由上层捕获降级）。"""
    import urllib.error
    import urllib.request

    url = str((endpoint or {}).get("endpoint") or "")
    if not url:
        raise ValueError("缺少 LLM endpoint")
    key = str((endpoint or {}).get("api_key") or "")
    headers = {"Content-Type": "application/json", "Accept": "application/json",
               "User-Agent": "bili-music-lyric-v2/1.0"}
    if key:
        headers["Authorization"] = "Bearer " + key
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=max(0.2, float(timeout_s or LLM_DEFAULT_TIMEOUT_S))) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as ex:
        try:
            detail = ex.read().decode("utf-8", "replace")[:200]
        except Exception:
            detail = ""
        raise RuntimeError("HTTP %s: %s" % (ex.code, detail))
    return json.loads(raw)


def _extract_llm_text(resp: Any) -> str:
    """从 OpenAI 兼容响应（或直接注入的字符串）中提取助手文本内容。"""
    if resp is None:
        return ""
    if isinstance(resp, str):
        return resp
    if isinstance(resp, bytes):
        return resp.decode("utf-8", "replace")
    if isinstance(resp, dict):
        choices = resp.get("choices")
        if isinstance(choices, list) and choices:
            c0 = choices[0]
            if isinstance(c0, dict):
                msg = c0.get("message")
                if isinstance(msg, dict):
                    content = msg.get("content")
                    if isinstance(content, str):
                        return content
                    if isinstance(content, list):
                        parts = []
                        for p in content:
                            if isinstance(p, dict) and isinstance(p.get("text"), str):
                                parts.append(p["text"])
                            elif isinstance(p, str):
                                parts.append(p)
                        return "".join(parts)
                if isinstance(c0.get("text"), str):
                    return c0["text"]
        for k in ("content", "output_text", "text"):
            if isinstance(resp.get(k), str):
                return resp[k]
    return ""


def _parse_llm_choice_text(text: str, allowed_ids: Sequence[str]) -> Tuple[Optional[str], str]:
    """严格解析模型输出：只接受唯一的 chosen_candidate_id；夹带任何其它字段/非候选 id 一律丢弃。"""
    allowed = set(str(x) for x in (allowed_ids or []))
    raw = str(text or "").strip()
    if not raw:
        return None, "模型返回空内容"
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I).strip()
    obj: Any = None
    try:
        obj = json.loads(cleaned)
    except Exception:
        m = re.search(r"\{[\s\S]{0,400}?\}", cleaned)
        if m:
            try:
                obj = json.loads(m.group(0))
            except Exception:
                obj = None
    if isinstance(obj, dict):
        if set(obj.keys()) != {"chosen_candidate_id"}:
            return None, "模型输出夹带非 chosen_candidate_id 字段，按铁律丢弃"
        chosen = str(obj.get("chosen_candidate_id") or "").strip()
        if chosen and chosen in allowed:
            return chosen, ""
        return None, "模型给出的 id 不在候选集合内，已丢弃"
    if cleaned in allowed:
        return cleaned, ""
    return None, "模型输出非候选 id 文本（疑似写词），已丢弃"


def _build_llm_select_body(payload: Dict[str, Any], allowed_ids: Sequence[str],
                           model: str, online: bool = False) -> Dict[str, Any]:
    """构造选候选请求：只把候选摘要（id/来源/匹配名/前 3 行样例）交给模型选 id，不让模型写歌词。"""
    briefs: List[Dict[str, Any]] = []
    for c in (payload.get("candidates") or [])[:20]:
        if not isinstance(c, dict):
            continue
        briefs.append({
            "cid": str(c.get("cid") or ""),
            "source": str(c.get("source") or "")[:40],
            "match": str(c.get("match") or "")[:80],
            "score": c.get("score"),
            "n_lines": c.get("n_lines"),
            "sample": [str(x)[:60] for x in (c.get("sample") or [])[:3]],
        })
    user_obj = {
        "query": str(payload.get("query") or "")[:120],
        "allowed_ids": [str(x) for x in allowed_ids],
        "candidates": briefs,
    }
    return {
        "model": model,
        "temperature": 0,
        "max_tokens": 48,
        "stream": False,
        "messages": [
            {"role": "system", "content": (
                "你是歌词候选选择器。只能从 allowed_ids 里选出与 query 最匹配的一个候选 id。"
                "只输出一个 JSON 对象：{\"chosen_candidate_id\": \"<allowed_ids 中的某个 id>\"}。"
                "禁止输出、改写、补全或排序任何歌词原文，禁止输出任何其它字段。"
            )},
            {"role": "user", "content": json.dumps(user_obj, ensure_ascii=False)},
        ],
    }


def _apply_online_reasoning_off(body: Dict[str, Any], online: bool) -> Dict[str, Any]:
    """W39: 在线思考型模型（deepseek-flash / Ling 等）关闭思考，避免 48 token 被思考吃光导致返回空内容。"""
    if online:
        body = dict(body)
        body.setdefault("reasoning_effort", "none")
        body["max_tokens"] = max(64, int(body.get("max_tokens") or 48))
    return body


def _sep_sandbox_root(env: Optional[Dict[str, str]] = None) -> str:
    """人声分离沙盒根目录（默认系统临时目录下 bm_lyric_v2_sandbox；绝不允许落在生产 lyrics/ 内）。"""
    e = os.environ if env is None else env
    root = str(e.get(SEP_SANDBOX_ENV) or "").strip() or os.path.join(tempfile.gettempdir(), "bm_lyric_v2_sandbox")
    root = os.path.abspath(root)
    lyrics_dir = os.path.abspath(os.path.join(_PROD_DIR, "lyrics"))
    try:
        if os.path.commonpath([root.lower(), lyrics_dir.lower()]) == lyrics_dir.lower():
            root = os.path.join(tempfile.gettempdir(), "bm_lyric_v2_sandbox")
    except Exception:
        pass
    os.makedirs(root, exist_ok=True)
    return root


def _run_with_hard_timeout(fn: Callable[..., Any], args: Tuple[Any, ...], timeout_s: float) -> Any:
    """守护线程硬超时执行：超时立即返回（不等后台线程结束），用于重型人声分离。"""
    box: Dict[str, Any] = {}

    def _target() -> None:
        try:
            box["value"] = fn(*args)
        except BaseException as ex:  # noqa: BLE001 - 异常原样回传给调用方
            box["error"] = ex

    th = threading.Thread(target=_target, daemon=True, name="bm-lyric-v2-sep")
    th.start()
    th.join(max(0.05, float(timeout_s)))
    if th.is_alive():
        raise FutureTimeout("timeout")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _default_sep_runner(audio_path: str, work_dir: str, timeout_s: Optional[float] = None,
                        payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """真实人声分离运行器（子进程隔离，安全不污染主进程 CUDA；返回 {"asr_lines": ...} 契约）。

    改为调用 media_tier_policy.run_sep_asr：使用 sep_env 子进程 bm_sep_runner（MDX / BS-RoFormer 梯度），
    再用本媒体预算档的梯度 ASR 对纯净人声识别。绝不 import vocal_separator_pro（其顶层强制 CPU），
    也不依赖外部参考目录 vocal_first_align.py。所有缓存写入 lyrics/_sep_cache/，不碰 KTV 与歌词缓存。
    """
    result: Dict[str, Any] = {"ok": False, "vocals_path": "", "asr_lines": [], "error": "", "steps": {}}
    try:
        os.makedirs(work_dir, exist_ok=True)
    except Exception as ex:
        result["error"] = "无法创建沙盒目录: %s" % ex.__class__.__name__
        return result
    try:
        import media_tier_policy as mtp
        pl = payload if isinstance(payload, dict) else {}
        b = str(pl.get("budget") or "").strip().lower()
        budget = b if b in ("auto", "eco", "balanced", "quality") else None
        lang = str(pl.get("asr_lang") or pl.get("lang") or "")
        # 上层 run_v2 对 vocal_sep 整体硬上限 60s（_call_with_timeout 内部 cap 60s），
        # 分离耗时随模型档位自适应，ASR 子进程超时留出余量并限制在 45s 内。
        budget_media = budget or 'balanced'
        asr_to = max(15.0, min(32.0, float(timeout_s or 55.0) * 0.58))
        t0 = time.monotonic()
        raw = mtp.run_sep_asr(audio_path, budget=budget_media, for_manual=True, lang=lang,
                              timeout_s=asr_to, sep_timeout_s=28, key=None)
        result["steps"]["sep_asr"] = {
            "ok": bool(raw.get("ok")), "sep_mode": raw.get("sep_mode") or "",
            "sep_label": raw.get("sep_label") or "", "asr_label": raw.get("asr_label") or "",
            "device": raw.get("device") or "", "model_id": raw.get("model_id") or "",
            "took_sec": raw.get("took"), "elapsed": round(time.monotonic() - t0, 2),
        }
        voc = str(raw.get("vocals_path") or "")
        result["vocals_path"] = voc
        if not raw.get("ok"):
            result["error"] = str(raw.get("error") or "分离人声识别失败")[:200]
            return result
        rows: List[List[Any]] = []
        for ln in raw.get("lines") or []:
            if not isinstance(ln, (list, tuple)) or len(ln) < 2:
                continue
            try:
                st = float(ln[0])
                ed = float(ln[2]) if len(ln) > 2 and ln[2] else st + 1.5
            except (TypeError, ValueError):
                continue
            txt = str(ln[1] or "").strip()
            if txt:
                rows.append([round(st, 2), txt, round(max(st + 0.3, ed), 2)])
        rows.sort(key=lambda x: x[0])
        result["steps"]["asr"] = {"ok": bool(rows), "n_lines": len(rows), "lang": str(raw.get("lang") or "")}
        if not rows:
            result["error"] = "分离人声 ASR 未产出有效读音行"
            return result
        result["asr_lines"] = rows
        result["ok"] = True
        return result
    except Exception as ex:
        result["error"] = "%s: %s" % (ex.__class__.__name__, str(ex)[:160])
        return result


def build_real_bindings(budget: str = "auto", llm_caller: Optional[Callable[..., Any]] = None,
                        sep_runner: Optional[Callable[..., Any]] = None,
                        env: Optional[Dict[str, str]] = None,
                        config: Optional[Dict[str, Any]] = None,
                        llm_timeout_s: Optional[float] = None,
                        sep_timeout_s: Optional[float] = None) -> Dict[str, Any]:
    """构造可直接注入 run_v2 的真实绑定（W34）。

    返回 dict：
        budget: 原样记录
        llm_select: fn(payload) -> {'chosen_candidate_id': <合法候选id>} | None
                    - 只通过 OpenAI 兼容 /chat/completions 让模型从候选里选 id；未配置/异常/越权一律返回 None；
                    - 返回对象永远只含 chosen_candidate_id 一个键；非候选 id 直接丢弃（不交给 run_v2）。
        vocal_sep: fn(payload) -> {'ok': True, 'asr_lines': [...]} | {'ok': False, 'error': ...} | None
                    - 仅 budget 为 balanced/quality 且存在本地可读音频时调用真实分离；
                    - 产物只写沙盒临时目录（BM_LYRIC_V2_SANDBOX 或系统临时目录），结束即清理；异常/超时降级。
        llm_configured / llm_model / llm_endpoint / llm_key_source / sep_enabled / state / meta
                    - 全部 JSON 可序列化，不含 api_key 明文。

    可选注入（测试/自定义）：
        llm_caller(endpoint, body, timeout_s) -> OpenAI 响应 dict 或 content str
        sep_runner(audio_path, work_dir, timeout_s, payload) -> dict(ok/vocals_path/asr_lines/error)
    """
    endpoint = _resolve_llm_endpoint(config=config, env=env)
    e = dict(os.environ if env is None else env)
    state: Dict[str, Any] = {
        "budget": str(budget or "auto"),
        "llm_calls": 0, "llm_ok": 0, "llm_last": "", "llm_last_error": "",
        "sep_calls": 0, "sep_ok": 0, "sep_last": "", "sep_last_error": "",
    }
    try:
        llm_to = float(llm_timeout_s) if llm_timeout_s else float(endpoint["timeout_s"])
    except (TypeError, ValueError):
        llm_to = LLM_DEFAULT_TIMEOUT_S
    try:
        sep_to = float(sep_timeout_s) if sep_timeout_s else SEP_DEFAULT_TIMEOUT_S
    except (TypeError, ValueError):
        sep_to = SEP_DEFAULT_TIMEOUT_S
    try:
        sandbox_root = _sep_sandbox_root(e)
    except Exception:
        sandbox_root = ""

    def llm_select(payload: Any) -> Optional[Dict[str, str]]:
        state["llm_calls"] += 1
        try:
            if not endpoint.get("configured"):
                state["llm_last"] = "not_configured"
                state["llm_last_error"] = "未配置 OpenAI 兼容端点(base_url/model/key)"
                return None
            pl = payload if isinstance(payload, dict) else {}
            allowed: List[str] = []
            for x in (pl.get("allowed_ids") or []):
                s = str(x or "").strip()
                if s and s not in allowed:
                    allowed.append(s)
            if not allowed:
                for c in (pl.get("candidates") or []):
                    if isinstance(c, dict) and c.get("cid"):
                        s = str(c.get("cid")).strip()
                        if s and s not in allowed:
                            allowed.append(s)
            if not allowed:
                state["llm_last"] = "no_candidates"
                state["llm_last_error"] = "无候选 id 可选"
                return None
            body = _build_llm_select_body(pl, allowed, endpoint["model"], online=(not bool(endpoint.get("is_local"))))
            body = _apply_online_reasoning_off(body, online=(not bool(endpoint.get("is_local"))))
            caller = llm_caller or _default_llm_http_caller
            resp = caller(endpoint, body, llm_to)
            content = _extract_llm_text(resp)
            chosen, why = _parse_llm_choice_text(content, allowed)
            if not chosen:
                state["llm_last"] = "rejected"
                state["llm_last_error"] = why
                return None
            state["llm_last"] = "ok"
            state["llm_ok"] += 1
            state["llm_last_error"] = ""
            return {"chosen_candidate_id": chosen}
        except Exception as ex:
            state["llm_last"] = "error"
            state["llm_last_error"] = "%s: %s" % (ex.__class__.__name__, str(ex)[:160])
            return None

    def vocal_sep(payload: Any) -> Optional[Dict[str, Any]]:
        state["sep_calls"] += 1
        work_dir = ""
        try:
            pl = payload if isinstance(payload, dict) else {}
            b = str(pl.get("budget") or budget or "").strip().lower()
            if b not in ("balanced", "quality"):
                state["sep_last"] = "budget_denied"
                state["sep_last_error"] = "预算档位 %s 不启用真实人声分离" % (b or "unknown")
                return None
            audio = str(pl.get("audio_path") or "").strip()
            if not audio or not os.path.isfile(audio):
                state["sep_last"] = "no_audio"
                state["sep_last_error"] = "缺少本地可读音频路径"
                return None
            if not sandbox_root:
                state["sep_last"] = "no_sandbox"
                state["sep_last_error"] = "沙盒目录不可用"
                return None
            work_dir = tempfile.mkdtemp(prefix="sep_", dir=sandbox_root)
            runner = sep_runner or _default_sep_runner
            try:
                if runner is _default_sep_runner:
                    raw = _run_with_hard_timeout(runner, (audio, work_dir, sep_to, pl), sep_to)
                else:
                    raw = runner(audio, work_dir, sep_to, pl)
            except FutureTimeout:
                state["sep_last"] = "timeout"
                state["sep_last_error"] = "真实人声分离超时(>%.0fs)" % sep_to
                return {"ok": False, "error": state["sep_last_error"]}
            if not isinstance(raw, dict):
                state["sep_last"] = "invalid"
                state["sep_last_error"] = "分离器返回类型非法(%s)" % type(raw).__name__
                return {"ok": False, "error": state["sep_last_error"]}
            if not raw.get("ok"):
                state["sep_last"] = "failed"
                state["sep_last_error"] = str(raw.get("error") or "人声分离失败")[:160]
                return {"ok": False, "error": state["sep_last_error"]}
            asr_lines = raw.get("asr_lines") or raw.get("segments") or raw.get("lines") or []
            if not asr_lines:
                state["sep_last"] = "no_asr"
                state["sep_last_error"] = "分离完成但缺少 asr_lines"
                return {"ok": False, "error": state["sep_last_error"]}
            state["sep_last"] = "ok"
            state["sep_ok"] += 1
            state["sep_last_error"] = ""
            return {"ok": True, "asr_lines": asr_lines, "vocals_path": str(raw.get("vocals_path") or "")}
        except Exception as ex:
            state["sep_last"] = "error"
            state["sep_last_error"] = "%s: %s" % (ex.__class__.__name__, str(ex)[:160])
            return {"ok": False, "error": state["sep_last_error"]}
        finally:
            # 无论成败都清理沙盒临时目录（分离产物只在调用期间存在于沙盒内）
            if work_dir:
                try:
                    shutil.rmtree(work_dir, ignore_errors=True)
                except Exception:
                    pass

    meta = {
        "budget": str(budget or "auto"),
        "llm_configured": bool(endpoint.get("configured")),
        "llm_model": str(endpoint.get("model") or ""),
        "llm_endpoint": str(endpoint.get("endpoint") or ""),
        "llm_key_source": str(endpoint.get("key_source") or "none"),
        "llm_timeout_s": llm_to,
        "sep_enabled": True,
        "sep_timeout_s": sep_to,
        "sep_sandbox_root": sandbox_root or "",
    }
    return {
        "budget": str(budget or "auto"),
        "llm_select": llm_select,
        "vocal_sep": vocal_sep,
        "llm_configured": meta["llm_configured"],
        "llm_model": meta["llm_model"],
        "llm_endpoint": meta["llm_endpoint"],
        "sep_enabled": True,
        "state": state,
        "meta": meta,
    }
