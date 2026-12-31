# -*- coding: utf-8 -*-
"""W56-S1：多层 Skill 嵌套路由核心（L0 元路由卡 → L1 场景 Skill → L2 子场景 Skill）。

定位
----
纯标准库模块，被 ``assistant_api.py``（嵌套 chat 流程）与 ``mcp_server_bili.py``（prompts/list/get + 可选 scene scope）
共同复用；Skill 源是 ``skills/*.json``（L0_router.json / L1_*.json / L2_*.json / index.json），
默认从本模块同级的 ``skills/`` 目录读取（``BM_SKILLS_DIR`` 可覆盖；开发态回退到 ``work/w56_skills/skills``）。

W56 与 W55 草稿的关键差异（按 CONTRACT.md 调整）
------------------------------------------------
1. **8 个模块方向**：lyric / playlist / playback / ui / settings / ai / chat / multimodal。
   ``ai`` 合并「AI 模型 + 系统诊断」（原 diag 降为 ai 的子场景 logs/status），新增 ``multimodal``（插件能力标注）。
2. **模型解耦**：本模块**不直连模型、不按尺寸/档位绑定 provider、不自建 fallback 链**。
   只把 Skill 声明的需求（``task`` = console_route / fuzzy_intent / lyric_select / lyric_align /
   lyric_proofread / multimodal / readonly_qa / longmix_judge + need_json/need_vision/tags）打包成
   CONTRACT §2 冻结请求，交给注入的 router adapter（W56-A 能力路由/统一网关）。
   没有 adapter 时 ``invoke_task`` 返回 ``ok=False, error=router_adapter_unavailable``，调用方回退平铺旧流程。
3. **4 主档 + 插件**：Skill 只声明能力需求（need_json/need_vision/lyric_rerank…），provider/tier
   （t0 0.8B/2B、t1 4B、t2 9B、t3 网关 Qwen4-35B-A3B；插件 lyric_rerank/json_fallback/multimodal/tiny_readonly 不占主档）
   由能力路由决定；本模块不做 auto 分档。
4. **Feature flag**：``BM_W56_SKILLS`` 默认 0（关闭=完全走平铺旧流程，prompts/list 仍返回 []）。
   支持 ``1/on/all`` 或按场景/子场景开：``lyric,ui.mv,playlist.mood_bili``。

不做的事（铁律）
----------------
- 不弱化宿主硬闸门：工具白名单（18/41）、参数白名单、`allow_control` 写权限、`_guard_reply` 回复守门全部保留；
  本模块只提供「场景工具子集」与场景级 scope 校验函数（``tool_allowed``），由调用方在其之后执行。
- 不修改任何用户数据/不发起 HTTP/不导入模型运行时；LLM 调用只通过 adapter 注入。
- Skill 缺失/损坏时全部函数安全降级（``load_skills`` 返回 ok=False，``build_plan`` 回退内置最小 chat 方案）。
"""
from __future__ import annotations

import importlib
import json
import os
import re
import threading
import time

VERSION = "w56-skill-router-2.0.0"
try:
    import paths as _paths
    _MOD_DIR = _paths.resource_root()
except Exception:
    _MOD_DIR = os.path.dirname(os.path.abspath(__file__))

SCENES = ("lyric", "playlist", "playback", "ui", "settings", "ai", "chat", "multimodal")
TASKS = ("console_route", "lyric_select", "lyric_align", "lyric_proofread",
         "fuzzy_intent", "multimodal", "readonly_qa", "longmix_judge")
#: 4 主档（仅文档/审计展示；Skill 不绑定档位，provider 由能力路由选择）
MAIN_TIERS = ("t0", "t1", "t2", "t3")
PLUGINS = ("lyric_rerank", "json_fallback", "multimodal", "tiny_readonly")
#: 兼容旧场景名（README/日志里的 diag → ai）
SCENE_ALIASES = {"diag": "ai", "qa": "chat", "vision": "multimodal"}
#: 能力路由 adapter 自动发现候选模块名（W56-A 落地后放同名模块即可被消费）
ADAPTER_MODULES = ("w56_router_adapter", "w56_capability_router", "ai_capability_router", "capability_router")
TAG_WHITELIST = ("lyric_rerank", "need_json", "need_vision", "vision", "audio", "multimodal",
                 "json_fallback", "tiny_readonly", "long_context", "fast")

DEFAULT_THRESHOLD = 0.55
RULE_OVERRIDE_MIN = 0.85
RULE_FALLBACK_MIN = 0.60

_LOCK = threading.RLock()
_STORE = None
_ADAPTER = None
_DISCOVERED = "unset"


# --------------------------------------------------------------------------- token 估算（与 lyric compact_prompt 同口径）
def estimate_tokens(text):
    s = str(text or "")
    cjk = len(re.findall(r"[\u4e00-\u9fff]", s))
    other = len(s) - cjk
    return int(round(cjk * 1.0419 + other * 0.3652))


# --------------------------------------------------------------------------- Feature flag：BM_W56_SKILLS
def skills_flag_raw():
    return str(os.environ.get("BM_W56_SKILLS", "0") or "0").strip()


def _flag_tokens():
    """返回 None=关闭；{'__all__'}=全开；否则为允许的 scene / scene.sub 集合。"""
    low = skills_flag_raw().lower()
    if low in ("", "0", "off", "false", "no", "none", "disabled"):
        return None
    if low in ("1", "on", "true", "yes", "all", "*"):
        return {"__all__"}
    toks = set(t for t in re.split(r"[,\s;]+", low) if t)
    return toks or None


def skills_enabled(scene=None, sub_scene=None):
    """BM_W56_SKILLS：默认 0=关；1/on=全开；或按场景/子场景白名单开（如 lyric,ui.mv）。

    scene=None 表示问「是否有任何场景开启」（L0 路由步骤 / MCP prompts 总闸）。
    """
    toks = _flag_tokens()
    if toks is None:
        return False
    if "__all__" in toks:
        return True
    if not scene:
        return True                       # 按场景开启：允许先做 L0 路由，再按结果判定
    sc = str(scene).strip().lower()
    sc = SCENE_ALIASES.get(sc, sc)
    if sc in toks:
        return True
    if sub_scene:
        sub = str(sub_scene).strip().lower()
        if ("%s.%s" % (sc, sub)) in toks:
            return True
    return False


def enabled_scenes():
    """当前 flag 允许的场景（列表；全开=SCENES；关闭=[]；未知 token 忽略）。"""
    toks = _flag_tokens()
    if toks is None:
        return []
    if "__all__" in toks:
        return list(SCENES)
    out = []
    for sc in SCENES:
        if sc in toks or any(t.startswith(sc + ".") for t in toks):
            out.append(sc)
    return out


# --------------------------------------------------------------------------- 目录解析与加载
def candidate_dirs():
    out = []
    env = str(os.environ.get("BM_SKILLS_DIR") or "").strip()
    if env:
        out.append(env)
    out.append(os.path.join(_MOD_DIR, "skills"))
    out.append(os.path.join(_MOD_DIR, os.pardir, "skills"))  # 开发态：new_modules/../skills
    out.append(os.path.join(_MOD_DIR, os.pardir, "work", "w56_skills", "skills"))
    out.append(os.path.join(_MOD_DIR, os.pardir, os.pardir, "work", "w56_skills", "skills"))
    out.append(os.path.join(_MOD_DIR, os.pardir, "w56_skills", "skills"))
    seen, uniq = set(), []
    for d in out:
        a = os.path.abspath(d)
        if a not in seen:
            seen.add(a)
            uniq.append(a)
    return uniq


def _find_dir():
    for d in candidate_dirs():
        if os.path.isfile(os.path.join(d, "L0_router.json")) and os.path.isfile(os.path.join(d, "index.json")):
            return d
    return ""


def _fallback_store(error=""):
    return {"ok": False, "dir": "", "error": error or "skills_dir_not_found", "l0": None, "l1": {}, "l2": {},
            "l2_by_scene": {}, "by_name": {}, "prompts": [], "hints": {"assistant": {}, "mcp": {}},
            "footers": {}, "threshold": DEFAULT_THRESHOLD, "loaded_at": 0.0}


def load_skills(force=False):
    """读取 skills/*.json，返回 store（缓存；force=True 强制重读）。失败时 ok=False 且不抛异常。"""
    global _STORE
    with _LOCK:
        if _STORE is not None and not force:
            return _STORE
        d = _find_dir()
        if not d:
            _STORE = _fallback_store("skills_dir_not_found: %s" % ";".join(candidate_dirs()))
            return _STORE
        try:
            with open(os.path.join(d, "index.json"), "r", encoding="utf-8") as f:
                index = json.load(f)
            with open(os.path.join(d, "L0_router.json"), "r", encoding="utf-8") as f:
                l0 = json.load(f)
            l1, l2, l2_by_scene = {}, {}, {}
            for sid, meta in (index.get("l1") or {}).items():
                with open(os.path.join(d, meta["file"]), "r", encoding="utf-8") as f:
                    sk = json.load(f)
                l1[sid] = sk
            for sid, meta in (index.get("l2") or {}).items():
                with open(os.path.join(d, meta["file"]), "r", encoding="utf-8") as f:
                    sk = json.load(f)
                l2[sid] = sk
                l2_by_scene.setdefault(sk.get("parent") or sid.split(".")[0], {})[sk.get("sub") or sid.split(".")[-1]] = sk
            store = {
                "ok": True, "dir": d, "error": "", "l0": l0, "l1": l1, "l2": l2, "l2_by_scene": l2_by_scene,
                "index": index,
                "prompts": list(index.get("prompts") or []),
                "hints": {"assistant": dict(index.get("assistant_hints") or {}), "mcp": dict(index.get("mcp_hints") or {})},
                "footers": dict(index.get("footers") or {}),
                "threshold": float(l0.get("confidence_threshold") or DEFAULT_THRESHOLD),
                "loaded_at": time.time(),
            }
            by_name = {l0.get("name"): {"level": 0, "skill": l0}}
            for sk in l1.values():
                by_name[sk.get("name")] = {"level": 1, "skill": sk}
            for sk in l2.values():
                by_name[sk.get("name")] = {"level": 2, "skill": sk}
            store["by_name"] = by_name
            _STORE = store
        except Exception as exc:  # pragma: no cover - 防御
            _STORE = _fallback_store("skills_load_error: %s: %s" % (type(exc).__name__, str(exc)[:120]))
        return _STORE


def reload_skills():
    with _LOCK:
        return load_skills(force=True)


def skills_info():
    st = load_skills()
    return {"ok": st["ok"], "version": VERSION, "dir": st["dir"], "error": st["error"],
            "l1": len(st["l1"]), "l2": len(st["l2"]), "prompts": len(st["prompts"]),
            "flag": skills_flag_raw(), "enabled": skills_enabled()}


# --------------------------------------------------------------------------- 能力路由 adapter（W56-A 消费接口）
def set_router_adapter(adapter):
    """注入能力路由/统一网关 adapter（测试 mock 或 W56-A 启动时注入）。

    adapter 需提供其一：
      - invoke_task(req, messages, max_tokens=..., temperature=..., timeout=...) -> dict
      - call_task(req, messages, max_tokens=..., temperature=..., timeout=...) -> dict
      - 可调用对象 adapter(req, messages, max_tokens=..., temperature=..., timeout=...) -> dict
    返回 dict 至少含 {ok, content?}；可选 provider_id/tier/model/usage/elapsed_sec/finish_reason。
    req 为 CONTRACT §2 冻结请求（见 task_request）。
    """
    global _ADAPTER
    with _LOCK:
        _ADAPTER = adapter
    return adapter


def get_router_adapter(refresh=False):
    """取当前 adapter：注入的 > BM_SKILL_ROUTER_ADAPTER 指定模块 > 自动发现候选模块；无则 None。"""
    global _DISCOVERED
    with _LOCK:
        if _ADAPTER is not None:
            return _ADAPTER
        spec = str(os.environ.get("BM_SKILL_ROUTER_ADAPTER") or "").strip()
        if spec:
            try:
                return importlib.import_module(spec)
            except Exception:
                return None
        if _DISCOVERED == "unset" or refresh:
            found = None
            for name in ADAPTER_MODULES:
                try:
                    mod = importlib.import_module(name)
                except Exception:
                    continue
                if callable(mod) or hasattr(mod, "invoke_task") or hasattr(mod, "call_task"):
                    found = mod
                    break
            _DISCOVERED = found
        return _DISCOVERED if _DISCOVERED != "unset" else None


def normalize_task(task):
    t = str(task or "").strip().lower()
    return t if t in TASKS else "console_route"


def _skill_router_meta(meta):
    if isinstance(meta, dict) and isinstance(meta.get("router"), dict):
        return meta["router"]      # 传整份 skill JSON 也兼容
    return meta if isinstance(meta, dict) else {}


def task_request(task, meta=None, platform="assistant", context_tokens=0, overrides=None):
    """打包 CONTRACT §2 能力路由请求：Skill 只声明需求，不选模型/不绑档位。

    冻结字段：{task, need_json, need_vision, lang, context_tokens, speed_pref, budget, allow_gateway}
    可选字段：capabilities（Skill 标注的能力标签，如 lyric_rerank / vision；白名单过滤）
    """
    m = _skill_router_meta(meta)
    ov = overrides if isinstance(overrides, dict) else {}
    task = normalize_task(ov.get("task") or task)
    need_json = m.get("need_json") if isinstance(m.get("need_json"), bool) else True
    need_vision = bool(m.get("need_vision"))
    if task == "multimodal":
        need_json = m.get("need_json") if isinstance(m.get("need_json"), bool) else True
    tags = []
    for t in (m.get("tags") or []):
        t = str(t).strip().lower()
        if t in TAG_WHITELIST and t not in tags:
            tags.append(t)
    req = {
        "task": task,
        "need_json": bool(need_json),
        "need_vision": bool(need_vision),
        "lang": str(m.get("lang") or "zh"),
        "context_tokens": int(context_tokens or 0),
        "speed_pref": str(m.get("speed_pref") or os.environ.get("BM_AI_SPEED_PREF") or "balanced"),
        "budget": str(ov.get("budget") or os.environ.get("BM_AI_BUDGET") or "auto"),
        "allow_gateway": bool(ov.get("allow_gateway") if isinstance(ov.get("allow_gateway"), bool)
                              else str(os.environ.get("BM_AI_ALLOW_GATEWAY", "1")).strip().lower()
                              not in ("0", "false", "no", "off")),
    }
    if tags:
        req["capabilities"] = tags
    return req


def _adapter_call(ad, req, messages, max_tokens, temperature, timeout):
    kw = {"max_tokens": max_tokens, "temperature": temperature, "timeout": timeout}
    if hasattr(ad, "invoke_task"):
        fn = ad.invoke_task
    elif hasattr(ad, "call_task"):
        fn = ad.call_task
    elif callable(ad):
        fn = ad
    else:
        return {"ok": False, "error": "router_adapter_no_invoke"}
    try:
        return fn(req, messages, **kw)
    except TypeError:
        return fn(req, messages)


def invoke_task(task, messages, scene=None, sub_scene=None, meta=None, platform="assistant",
                max_tokens=512, temperature=0.2, timeout=None, context_tokens=0, overrides=None, adapter=None):
    """声明 task 需求 → 能力路由 adapter → 统一网关；返回统一结构 {ok, content, provider_id, tier, ...}。

    本模块不直连模型、不按模型尺寸/档位挑 provider、不自建 fallback 链。
    adapter 不可用 → {ok: False, error: 'router_adapter_unavailable'}（调用方回退平铺旧流程）。
    """
    m = meta if meta is not None else (skill_meta(scene, sub_scene) if scene else None)
    if m is None and scene:
        m = {}
    req = task_request(task, meta=m, platform=platform, context_tokens=context_tokens, overrides=overrides)
    ad = adapter if adapter is not None else get_router_adapter()
    if ad is None:
        return {"ok": False, "error": "router_adapter_unavailable", "task": req["task"], "req": req}
    t0 = time.time()
    try:
        res = _adapter_call(ad, req, messages, max_tokens, temperature, timeout)
    except Exception as exc:
        return {"ok": False, "error": "router_adapter_error: %s: %s" % (type(exc).__name__, str(exc)[:120]),
                "task": req["task"], "req": req, "elapsed_sec": round(time.time() - t0, 2)}
    if not isinstance(res, dict):
        return {"ok": False, "error": "router_adapter_bad_result", "task": req["task"], "req": req,
                "elapsed_sec": round(time.time() - t0, 2)}
    out = dict(res)
    out["ok"] = bool(out.get("ok", bool(out.get("content"))))
    out["task"] = req["task"]
    out["req"] = req
    out.setdefault("elapsed_sec", round(time.time() - t0, 2))
    return out


# --------------------------------------------------------------------------- 文本拼装（单一来源：index hints/footers + skill body）
def _platform_of(platform):
    return "assistant" if str(platform or "").lower() == "assistant" else "mcp"


def _body_for(skill, plat):
    if plat == "assistant" and skill.get("assistant_body"):
        return str(skill.get("assistant_body") or "").strip()
    return str(skill.get("body") or "").strip()


def _tool_block(tools, hints, plat, footers):
    if not tools:
        footer = footers.get("assistant_no_tool" if plat == "assistant" else "mcp_no_tool") or ""
        block = ("【本场景不调用任何工具】actions 必须为 []。" if plat == "assistant"
                 else "【本场景不调用任何工具】不要发起 tools/call。")
        return block, footer
    footer = footers.get(plat) or ""
    block = "【本场景工具（只能用这些，参数只能用列出的键；括号内?为可选）】\n" + "\n".join(
        "- " + (hints.get(t) or ("%s{} 见工具 schema" % t)) for t in tools)
    return block, footer


def compose_skill_prompt(skill, platform="mcp", store=None, tools=None):
    """把一个 L1/L2 skill 拼成该平台的 system 提示（body + 工具子集提示 + 页脚）。tools=None 用 skill 自带子集。"""
    store = store or load_skills()
    plat = _platform_of(platform)
    hints = (store.get("hints") or {}).get(plat) or {}
    footers = store.get("footers") or {}
    body = _body_for(skill, plat)
    if tools is None:
        tools = list(skill.get("assistant_tools" if plat == "assistant" else "mcp_tools") or [])
    tools = [str(t) for t in tools]
    block, footer = _tool_block(tools, hints, plat, footers)
    return (body + "\n" + block + ("\n" + footer if footer else "")).strip()


# --------------------------------------------------------------------------- L0 路由卡
def router_text():
    st = load_skills()
    if st["ok"] and st["l0"]:
        return str(st["l0"].get("body") or "")
    # 兜底：skill 目录缺失时的最小路由卡（8 方向，含多模态）
    return ("路由用户话术到场景，只输出JSON：{\"scene\":\"\",\"sub_scene\":null,\"confidence\":0.0,\"need_tools\":true}\n"
            "scene: lyric歌词/playlist歌单搜索/playback播放控制/ui界面外观/settings设置项/ai模型与诊断/chat普通问答/multimodal图片语音。\n"
            "拿不准→chat且confidence<0.55、need_tools=false；纯问答 need_tools=false，其余true。")


def route_task():
    """L0 路由步骤声明的 task（默认 console_route）。"""
    st = load_skills()
    meta = ((st.get("l0") or {}).get("router") or {}) if st["ok"] else {}
    return normalize_task(meta.get("task") or "console_route")


def router_messages(message, ctx=None, allow_control=None, platform="assistant"):
    """构造 L0 路由调用的 messages（很小：约 350–480 tokens）。"""
    ctx = ctx if isinstance(ctx, dict) else {}
    title = str(ctx.get("title") or ctx.get("cur_title") or "").strip()[:40]
    plat = _platform_of(platform)
    user = "用户原话：%s\n上下文：allow_control=%s；当前曲：%s；平台：%s\n只输出路由JSON。" % (
        str(message or "").strip()[:300], "true" if allow_control else "false", title or "未知", plat)
    return [{"role": "system", "content": router_text()}, {"role": "user", "content": user}]


# --------------------------------------------------------------------------- 规则预判（零 token 快速路径 / 回退）
_RULES = [
    # (scene, sub, base, patterns)  patterns: 普通子串 或 以 "re:" 开头的正则
    ("multimodal", "image", 7, ["截图", "识图", "看图", "图片", "图像", "这张图", "图里", "ocr", "文字识别",
                                "画面里", "照片", "海报"]),
    ("multimodal", "audio", 7, ["录音", "转写", "语音识别", "语音", "哼唱", "音频识别", "音频理解", "听写",
                                "这段音频", "音频"]),
    ("playlist", "play", 6, ["切到", "切回", "切歌单", "换歌单", "播放这个歌单", "放这个歌单", "播放刚才",
                             "上一个歌单", "刚才那个歌单", "刚才的歌单", "应用歌单", "对应的歌单", "直接播放歌单",
                             "回歌单", "回刚才", "切到对应"]),
    ("playback", "control", 6, ["上一首", "下一首", "切歌", "换一首", "暂停", "继续播放", "音量", "静音",
                                "小声", "大声", "随机播放", "单曲循环", "循环播放", "跳到", "快进", "后退", "继续"]),
    ("playback", "search_play", 5, ["放一首", "播放一首", "放首", "播一首", "听一下", "放一下", "找一首", "找首歌",
                                    "帮我放", "想听"]),
    ("ui", "mood_preset", 6, ["五彩斑斓", "赛博朋克", "高燃炸场", "温柔治愈", "氛围感", "氛围", "高级感", "高级",
                              "审美", "气质", "少女心", "复古", "海风", "ktv", "极简", "唯美", "高燃", "治愈", "赛博"]),
    ("ui", "mv", 6, ["re:(^|[^a-z])mv([^a-z]|$)", "mv画面", "全屏mv", "看mv", "放mv", "背景视频", "mv小窗"]),
    ("ui", "opacity", 6, ["透明度", "太实", "毛玻璃", "磨砂", "不透明", "变透明", "透明", "模糊", "背景虚化"]),
    ("lyric", "translate_fallback", 6, ["翻译", "注音", "罗马音", "谐音", "繁简", "繁体", "双语", "假名"]),
    ("lyric", "proofread", 6, ["校对", "去署名", "错别字", "重复行", "清理歌词"]),
    ("lyric", "longmix", 6, ["长混剪", "混剪", "串烧", "合集", "连唱", "多歌手"]),
    ("lyric", "align", 6, ["打轴", "对齐", "时间轴", "重排", "不同步", "时间对不上", "对不上", "慢半拍", "快半拍"]),
    ("lyric", "find", 6, ["原词", "歌词不对", "歌词错", "找不到歌词", "没歌词", "缺词", "错词", "找歌词", "歌词呢",
                          "重新找", "没有歌词", "歌词有误", "错版", "歌词好像"]),
    ("lyric", "layout", 6, ["歌词字号", "歌词版式", "歌词特效", "歌词显示", "歌词隐藏", "歌词对齐", "歌词滚动",
                            "歌词大小", "歌词换", "炫一点", "歌词位置"]),
    ("lyric", None, 4, ["歌词"]),
    ("settings", "search", 5, ["在哪", "哪里改", "怎么设置", "设置项", "入口"]),
    ("settings", "apply", 6, ["自动音量", "自动色调", "自动舞台", "封面形态", "歌词描边", "描边", "字体", "界面缩放",
                              "缩放", "音画偏移", "偏移", "署名行", "翻译显示", "填色", "切句动效"]),
    ("ai", "budget", 6, ["预算", "省电", "eco", "balanced", "quality", "优先本地", "选型", "顺序", "换模型", "切模型",
                         "换个模型", "换一个模型", "切换模型"]),
    ("ai", "deploy", 6, ["加载模型", "启动模型", "部署", "下载模型", "测试ai", "启动2b", "停止模型", "本地模型",
                         "加载2b", "加载本地"]),
    ("ai", "model_status", 6, ["现在用什么模型", "哪个模型", "模型列表", "可用模型", "ai能力", "显存", "什么模型",
                               "用的模型", "模型状态"]),
    ("ai", "logs", 6, ["日志", "报错", "错误", "异常", "崩溃", "出错", "error", "看看为什么", "怎么回事"]),
    ("ai", "status", 5, ["状态", "运行怎么样", "有没有在跑", "正常吗", "缓存", "进度", "为什么没歌词", "当前播放",
                         "现在放的", "正在放", "放的什么", "什么歌", "哪首歌", "卡顿"]),
    ("ai", None, 4, ["模型", "ai", "系统"]),
    ("playlist", "mood_bili", 5, ["歌单", "来点", "来几首", "推荐", "心情", "emo", "放松", "古风", "亢奋", "助眠",
                                  "没听过", "ai翻唱", "按我口味", "喜好", "来20首", "按我喜好", "想听"]),
    ("playlist", "search", 4, ["有哪些", "有没有", "搜歌", "曲库", "统计", "口味", "常听", "多少首", "找歌", "歌手",
                               "喜欢听", "听什么", "我的口味"]),
    ("ui", "stage", 6, ["舞台", "布局", "导演", "避让"]),
    ("ui", "single_setting", 4, ["主题", "配色", "樱粉", "星夜", "海盐", "暖金", "绯红", "亮色", "暗色", "弹幕",
                                 "律动", "抖动", "外圈", "封面", "动效", "特效", "切句", "面板"]),
    ("ui", None, 4, ["背景", "颜色", "界面", "画面", "好看"]),
    ("chat", None, 3, ["你好", "谢谢", "你能做什么", "你会什么", "闲聊", "天气", "笑话", "随便聊"]),
]


def _hit(msg, pat):
    if pat.startswith("re:"):
        try:
            return bool(re.search(pat[3:], msg))
        except Exception:
            return False
    return pat in msg


def rule_route(message, ctx=None):
    """零 token 规则预判。返回 {scene, sub_scene, confidence, need_tools, hits, source:'rule'}。"""
    msg = str(message or "").strip()
    low = msg.lower()
    hits = []
    best = {"scene": "chat", "sub": None, "score": 0}
    for scene, sub, base, pats in _RULES:
        matched = [p for p in pats if _hit(low, p)]
        if not matched:
            continue
        score = base + (len(matched) - 1)
        if score > best["score"]:
            best = {"scene": scene, "sub": sub, "score": score, "raw_score": score}
            hits = ["%s/%s:%s" % (scene, sub or "-", ",".join(matched[:4]))]
    scene, sub = best["scene"], best["sub"]

    # ---- 歧义消解（有序覆盖）
    if "上一首" in msg:
        scene, sub = "playback", "control"
        best["score"] = max(best["score"], 8)
    if ("歌单" in msg) and any(k in msg for k in ("切到", "切回", "切换", "播放这个", "放这个", "播放刚才", "直接播放", "应用", "切歌单", "换歌单", "回歌单", "对应")):
        scene, sub = "playlist", "play"
        best["score"] = max(best["score"], 9)
    if "五彩斑斓" in msg:
        scene, sub = "ui", "mood_preset"
        best["score"] = max(best["score"], 10)
    if scene == "ai":
        for kw in ("预算", "省电", "eco", "balanced", "quality", "优先本地", "选型", "顺序", "换模型", "切模型",
                   "换个模型", "换一个模型", "切换模型", "用哪个", "换"):
            if kw in low:
                scene, sub = "ai", "budget"
                break
        if any(k in msg for k in ("现在用什么", "哪个模型", "什么模型", "模型列表", "可用模型", "哪些模型", "用的模型", "模型状态")):
            scene, sub = "ai", "model_status"
    if ("自动音量" in msg) or ("音量" in msg and "自动" in msg):
        scene, sub = "settings", "apply"
        best["score"] = max(best["score"], 9)
    if scene == "playlist" and "歌单" not in msg and any(k in msg for k in ("有没有", "有哪些", "多少首", "找歌")):
        sub = "search"
    if any(k in msg for k in ("喜欢听", "听什么", "常听", "我的口味")):
        scene, sub = "playlist", "search"
        best["score"] = max(best["score"], 8)
    if scene == "chat" and any(k in msg for k in ("找一首", "找首歌")):
        scene, sub = "playback", "search_play"
        best["score"] = max(best["score"], 7)
    if scene == "lyric" and sub is None and any(k in msg for k in ("特效", "字号", "版式", "显隐", "隐藏", "显示方式")):
        sub = "layout"
    # sub 必须在场景已知子场景内
    store = load_skills()
    if store["ok"]:
        valid = (store["l2_by_scene"].get(scene) or {})
        if sub is not None and sub not in valid:
            sub = None
    if scene == "chat" and best["score"] <= 0:
        conf = 0.30
    else:
        conf = min(0.95, round(0.55 + 0.06 * best["score"], 2))
    need_tools = scene not in ("chat", "multimodal")
    return {"ok": True, "scene": scene, "sub_scene": sub, "confidence": conf, "need_tools": need_tools,
            "hits": hits, "score": best.get("score", 0), "source": "rule"}


def _rule_sub(scene, message):
    """在已知 scene 内用规则挑子场景（LLM 没给 sub_scene 时用）；不跨场景。"""
    r = rule_route(message)
    return r.get("sub_scene") if r.get("scene") == scene else None


# --------------------------------------------------------------------------- L0 模型路由结果解析/合并
def normalize_route(obj):
    """校验模型输出的路由 JSON；非法返回 None。"""
    store = load_skills()
    if store["ok"]:
        valid_scenes = set(store["l1"].keys())
    else:
        valid_scenes = set(SCENES)
    if isinstance(obj, str):
        try:
            obj = json.loads(obj)
        except Exception:
            obj = None
    if not isinstance(obj, dict):
        return None
    scene = str(obj.get("scene") or "").strip().lower()
    scene = SCENE_ALIASES.get(scene, scene)
    if scene not in valid_scenes:
        return None
    raw_sub = obj.get("sub_scene")
    sub = None
    if isinstance(raw_sub, str) and raw_sub.strip().lower() not in ("", "null", "none", "-", "无"):
        cand = raw_sub.strip().lower()
        allowed = (store["l2_by_scene"].get(scene) or {}) if store["ok"] else {}
        if cand in allowed:
            sub = cand
    try:
        conf = float(obj.get("confidence"))
    except Exception:
        conf = 0.5
    conf = max(0.0, min(1.0, conf))
    nt = obj.get("need_tools")
    if isinstance(nt, bool):
        need_tools = nt
    elif isinstance(nt, str):
        need_tools = nt.strip().lower() in ("true", "1", "yes", "是")
    else:
        need_tools = None
    return {"scene": scene, "sub_scene": sub, "raw_sub": raw_sub if isinstance(raw_sub, str) else None,
            "confidence": round(conf, 3), "need_tools": need_tools, "source": "llm"}


def _default_need_tools(scene):
    return scene not in ("chat", "multimodal")


def merge_route(llm_route, rule, threshold=None, message=""):
    """LLM 路由 + 规则预判 → 最终路由（含低置信回退/规则纠错）。"""
    store = load_skills()
    thr = float(threshold if threshold is not None else (store.get("threshold") or DEFAULT_THRESHOLD))
    rule = rule if isinstance(rule, dict) else rule_route(message)
    r_scene = rule.get("scene") or "chat"
    r_sub = rule.get("sub_scene")
    r_conf = float(rule.get("confidence") or 0.3)
    out = {"ok": True, "scene": "chat", "sub_scene": None, "confidence": r_conf, "need_tools": False,
           "low_confidence": True, "source": "low_conf_clarify", "llm": llm_route, "rule": rule, "threshold": thr}
    if llm_route is not None and float(llm_route.get("confidence") or 0.0) >= thr:
        scene = llm_route["scene"]
        sub = llm_route.get("sub_scene")
        src = "llm"
        if sub is None:
            rsub = _rule_sub(scene, message)
            if rsub:
                sub = rsub
                src = "llm+rule_sub"
        nt = llm_route.get("need_tools")
        if nt is None:
            nt = _default_need_tools(scene)
        if scene in ("chat", "multimodal"):
            nt = False
        out.update({"scene": scene, "sub_scene": sub, "confidence": float(llm_route["confidence"]),
                    "need_tools": bool(nt), "low_confidence": False, "source": src})
        return out
    if llm_route is not None and r_scene != "chat" and r_conf >= RULE_OVERRIDE_MIN:
        out.update({"scene": r_scene, "sub_scene": r_sub, "confidence": r_conf,
                    "need_tools": bool(rule.get("need_tools", True)) and r_scene not in ("chat", "multimodal"),
                    "low_confidence": True, "source": "rule_override"})
        return out
    if llm_route is None and r_scene != "chat" and r_conf >= RULE_FALLBACK_MIN:
        out.update({"scene": r_scene, "sub_scene": r_sub, "confidence": r_conf,
                    "need_tools": bool(rule.get("need_tools", True)) and r_scene not in ("chat", "multimodal"),
                    "low_confidence": False, "source": "rule_fallback"})
        return out
    # 低置信 → 不调工具，澄清/轻量回答
    out.update({"scene": "chat", "sub_scene": None, "confidence": max(0.3, min(0.5, r_conf)),
                "need_tools": False, "low_confidence": True, "source": "low_conf_clarify"})
    return out


# --------------------------------------------------------------------------- 分级计划（L1/L2 加载 + 工具子集）
def skill_meta(scene, sub_scene=None, store=None):
    """取 skill 的 router 元数据（L2 优先，其次 L1）；无则 {}。"""
    store = store or load_skills()
    if not store["ok"]:
        return {}
    sc = SCENE_ALIASES.get(str(scene or "").strip().lower(), str(scene or "").strip().lower())
    l1 = store["l1"].get(sc) or {}
    meta = None
    if sub_scene:
        l2 = (store["l2_by_scene"].get(sc) or {}).get(str(sub_scene).strip().lower())
        if l2:
            meta = l2.get("router")
    if not isinstance(meta, dict):
        meta = l1.get("router")
    return meta if isinstance(meta, dict) else {}


def task_for(scene, sub_scene=None):
    """该场景/子场景执行步骤声明的 task（未声明→console_route）。"""
    return normalize_task(skill_meta(scene, sub_scene).get("task") or "console_route")


def scene_tools(scene, sub=None, platform="assistant"):
    store = load_skills()
    plat = _platform_of(platform)
    if not store["ok"]:
        return []
    scene = SCENE_ALIASES.get(str(scene or "").strip().lower(), str(scene or "").strip().lower())
    if scene not in store["l1"]:
        return []
    if sub:
        sk2 = (store["l2_by_scene"].get(scene) or {}).get(sub)
        if sk2:
            return list(sk2.get("assistant_tools" if plat == "assistant" else "mcp_tools") or [])
    return list(store["l1"][scene].get("assistant_tools" if plat == "assistant" else "mcp_tools") or [])


def tool_allowed(tool_name, allowed):
    """场景 scope 判定：allowed=None 表示不启用 scope（老流程）；[] 表示本场景禁止任何工具。"""
    if allowed is None:
        return True
    return str(tool_name or "") in set(allowed)


def build_plan(scene, sub_scene=None, platform="assistant", message="", allow_control=None, ctx=None,
               tool_map=None, need_tools=None):
    """按路由结果加载 L1(+L2) Skill，产出 system 提示与本场景白名单子集。

    - 工具名字若不在 tool_map（生产 TOOLS/TOOL_MAP）内会被剔除（防 skill 与工具表漂移）；
    - need_tools is False 或 本场景无工具（chat / multimodal / ai 子场景无助手工具）→ allowed_tools=[]；
    - L2 子技能按需加载：sub_scene 命中→加载；未命中→用规则在 scene 内挑一个（sub_fallback=True）。
    - 输出带 router_task / capabilities（供调用方把需求交给能力路由，不在本模块选模型）。
    """
    store = load_skills()
    plat = _platform_of(platform)
    scene = SCENE_ALIASES.get(str(scene or "").strip().lower(), str(scene or "").strip().lower())
    if (not store["ok"]) or scene not in store["l1"]:
        scene = "chat"
    if scene not in store["l1"]:
        sys_prompt = ("你是播放器助手。只输出JSON：{\"reply\":\"...\",\"actions\":[]}。"
                      "本场景不调用任何工具；简短中文回答。")
        return {"ok": False, "scene": "chat", "sub_scene": None, "skill_ids": [], "title": "fallback",
                "system_prompt": sys_prompt, "allowed_tools": [], "l1_tools": [], "sub_fallback": False,
                "sub_requested": sub_scene, "token_est": estimate_tokens(sys_prompt), "need_tools": False,
                "degraded": "skills_unavailable", "router_task": "console_route", "capabilities": {}}
    l1 = store["l1"][scene]
    sub = None
    l2 = None
    sub_fallback = False
    req_sub = str(sub_scene or "").strip().lower() or None
    subs = store["l2_by_scene"].get(scene) or {}
    if req_sub and req_sub in subs:
        sub, l2 = req_sub, subs[req_sub]
    else:
        rsub = _rule_sub(scene, message) if message else None
        if rsub and rsub in subs:
            sub, l2, sub_fallback = rsub, subs[rsub], True
    key = "assistant_tools" if plat == "assistant" else "mcp_tools"
    l1_tools = list(l1.get(key) or [])
    tools = list(l2.get(key) or []) if l2 else l1_tools
    if tool_map is not None:
        tools = [t for t in tools if t in tool_map]
    nt = need_tools if isinstance(need_tools, bool) else True
    if (not nt) or scene in ("chat", "multimodal"):
        tools = []
    tools = sorted(set(tools), key=lambda x: (l1_tools.index(x) if x in l1_tools else 99, x))

    body_l1 = _body_for(l1, plat)
    parts = ["【场景 Skill｜%s（%s）】" % (l1.get("name") or ("scene_" + scene), l1.get("title") or scene), body_l1]
    skill_ids = [str(l1.get("name") or ("scene_" + scene))]
    title = str(l1.get("title") or scene)
    meta = l1.get("router") if isinstance(l1.get("router"), dict) else {}
    if l2 is not None:
        parts += ["【子场景 Skill｜%s（%s）】" % (l2.get("name"), l2.get("title") or sub), str(l2.get("body") or "")]
        skill_ids.append(str(l2.get("name")))
        title = "%s / %s" % (title, l2.get("title") or sub)
        if isinstance(l2.get("router"), dict):
            meta = l2["router"]
    hints = (store.get("hints") or {}).get(plat) or {}
    footers = store.get("footers") or {}
    block, footer = _tool_block(tools, hints, plat, footers)
    sys_prompt = "\n".join(parts) + "\n" + block + ("\n" + footer if footer else "")
    caps = {}
    if isinstance(meta, dict):
        caps = {"task": normalize_task(meta.get("task") or "console_route"),
                "need_json": bool(meta.get("need_json", True)),
                "need_vision": bool(meta.get("need_vision")),
                "tags": list(meta.get("tags") or [])}
    return {
        "ok": True, "scene": scene, "sub_scene": sub, "sub_requested": req_sub, "sub_fallback": sub_fallback,
        "skill_ids": skill_ids, "title": title, "system_prompt": sys_prompt, "allowed_tools": tools,
        "l1_tools": l1_tools, "need_tools": bool(tools), "token_est": estimate_tokens(sys_prompt),
        "degraded": "", "router_task": caps.get("task") or "console_route", "capabilities": caps,
    }


def build_mcp_scene_prompt(scene, sub_scene=None, message=""):
    """给 MCP prompts/get 用：返回 (title, text) 或 (None, None)。"""
    plan = build_plan(scene, sub_scene=sub_scene, platform="mcp", message=message, need_tools=True)
    if not plan.get("ok"):
        return None, None
    return plan["title"], plan["system_prompt"]


# --------------------------------------------------------------------------- 公共描述（接口/审计/验证）
def public_route(route, plan=None):
    r = route if isinstance(route, dict) else {}
    p = plan if isinstance(plan, dict) else {}
    return {
        "scene": r.get("scene") or p.get("scene") or "chat",
        "sub_scene": r.get("sub_scene") if r.get("sub_scene") is not None else p.get("sub_scene"),
        "confidence": r.get("confidence"),
        "need_tools": r.get("need_tools") if r.get("need_tools") is not None else p.get("need_tools"),
        "low_confidence": bool(r.get("low_confidence")),
        "source": r.get("source") or "",
        "skill_ids": list(p.get("skill_ids") or []),
        "allowed_tools": list(p.get("allowed_tools") or []),
        "tool_count": len(p.get("allowed_tools") or []),
        "skill_tokens_est": p.get("token_est"),
        "sub_fallback": bool(p.get("sub_fallback")),
        "sub_requested": p.get("sub_requested"),
        "router_task": p.get("router_task") or task_for(p.get("scene"), p.get("sub_scene")),
        "capabilities": dict(p.get("capabilities") or {}),
    }


def public_info(platform="assistant", tool_names=None):
    store = load_skills()
    plat = _platform_of(platform)
    info = {"available": bool(store["ok"]), "version": VERSION,
            "flag": {"env": "BM_W56_SKILLS", "raw": skills_flag_raw(), "enabled": skills_enabled(),
                     "scenes": enabled_scenes()},
            "adapter": {"injected": _ADAPTER is not None,
                        "available": get_router_adapter() is not None},
            "skills_dir": store["dir"], "error": store["error"],
            "threshold": store.get("threshold") or DEFAULT_THRESHOLD,
            "main_tiers": list(MAIN_TIERS), "plugins": list(PLUGINS),
            "l1_count": len(store["l1"]), "l2_count": len(store["l2"]), "prompt_count": len(store["prompts"]),
            "l0_tokens_est": estimate_tokens(router_text()), "scenes": []}
    if store["ok"]:
        names = set(tool_names) if tool_names is not None else None
        for sid in SCENES:
            sk = store["l1"].get(sid)
            if not sk:
                continue
            tools = list(sk.get("assistant_tools" if plat == "assistant" else "mcp_tools") or [])
            if names is not None:
                tools = [t for t in tools if t in names]
            l2s = store["l2_by_scene"].get(sid) or {}
            info["scenes"].append({
                "id": sid,
                "label": (next((s.get("label") for s in (store["l0"].get("scenes") or []) if s.get("id") == sid), sid)),
                "title": sk.get("title"), "sub_scenes": list(l2s.keys()),
                "tools": tools, "tool_count": len(tools),
                "need_tools_default": bool(sk.get("need_tools_default", len(tools) > 0)),
                "router_task": task_for(sid),
                "capabilities": dict(sk.get("router") or {}),
                "plugin": sk.get("plugin"),
                "sub_prompts": [v.get("name") for v in l2s.values()],
            })
    return info


# --------------------------------------------------------------------------- MCP prompts/list & prompts/get
_PROMPT_ARGUMENTS = [
    {"name": "message", "description": "可选：用户原话（用于规则预判补充提示，不会改 Skill 正文）", "required": False},
    {"name": "platform", "description": "可选：assistant | mcp（默认 mcp）", "required": False},
]


def _prompt_scene_enabled(scene):
    """L1 场景 Skill 是否可列出：场景整体开启，或该场景下某个子场景被按场景白名单开启（如 ui.mv）。"""
    if skills_enabled(scene):
        return True
    toks = _flag_tokens()
    sc = str(scene or "").strip().lower()
    if toks and "__all__" not in toks:
        return any(t.startswith(sc + ".") for t in toks)
    return False


def _prompt_enabled(p):
    lvl = p.get("level")
    if lvl == 0:
        return skills_enabled()
    if lvl == 1:
        return _prompt_scene_enabled(p.get("scene"))
    if lvl == 2:
        return skills_enabled(p.get("scene"), p.get("sub"))
    return False


def list_prompts(only_enabled=True):
    """MCP prompts/list：L0 路由卡 + 8 个 L1 场景 + 28 个 L2 子技能（共 37 个）；only_enabled 按 BM_W56_SKILLS 过滤。"""
    store = load_skills()
    if not store["ok"]:
        return []
    out = []
    for p in store["prompts"]:
        if only_enabled and not _prompt_enabled(p):
            continue
        out.append({"name": p.get("name"), "title": p.get("title") or p.get("name"),
                    "description": p.get("description") or "",
                    "arguments": [dict(a) for a in _PROMPT_ARGUMENTS]})
    return out


def get_prompt(name, arguments=None):
    """MCP prompts/get：返回 {description, messages:[{role:'user',content:{type:'text',text}}]}；未知/未启用返回 None。"""
    store = load_skills()
    if not store["ok"]:
        return None
    args = arguments if isinstance(arguments, dict) else {}
    paras = {}
    raw_args = args.get("arguments")
    if isinstance(raw_args, list):
        paras.update({str(a.get("name")): a.get("value") for a in raw_args if isinstance(a, dict)})
    elif isinstance(raw_args, dict):
        paras.update({str(k): v for k, v in raw_args.items()})
    for k, v in args.items():
        if k not in ("arguments", "name") and k not in paras:
            paras[k] = v
    message = str(paras.get("message") or "").strip()[:600]
    plat = _platform_of(paras.get("platform") or "mcp")
    ent = store["by_name"].get(str(name or ""))
    if not ent:
        return None
    level, sk = ent["level"], ent["skill"]
    if level == 0:
        if not skills_enabled():
            return None
        text = router_text()
        if message:
            r = rule_route(message)
            text += ("\n\n【规则预判参考（非结论）】scene=%s；sub_scene=%s；confidence=%.2f；need_tools=%s。"
                     "若与语义不符以你自己判断为准。" % (r.get("scene"), r.get("sub_scene") or "null",
                                                     float(r.get("confidence") or 0.0),
                                                     "true" if r.get("need_tools") else "false"))
        desc = sk.get("description") or ""
    elif level == 1:
        if not _prompt_scene_enabled(sk.get("id")):
            return None
        text = "【场景 Skill｜%s（%s）】\n%s" % (sk.get("name"), sk.get("title") or "", compose_skill_prompt(sk, plat, store))
        if message:
            r = rule_route(message)
            sub_hint = r.get("sub_scene") if r.get("scene") == sk.get("id") else None
            if sub_hint:
                text += ("\n\n【本句规则预判子场景】%s（可再 prompts/get 取对应子 Skill：%s）"
                         % (sub_hint, ", ".join(v.get("name") for v in (store["l2_by_scene"].get(sk.get("id")) or {}).values())))
        desc = sk.get("description") or ""
    else:
        if not skills_enabled(sk.get("parent"), sk.get("sub")):
            return None
        text = "【子场景 Skill｜%s（%s｜归属 %s）】\n%s" % (
            sk.get("name"), sk.get("title") or "", sk.get("parent") or "", compose_skill_prompt(sk, plat, store))
        desc = sk.get("description") or ""
    return {"description": desc, "messages": [{"role": "user", "content": {"type": "text", "text": text}}]}


__all__ = [
    "VERSION", "SCENES", "TASKS", "MAIN_TIERS", "PLUGINS", "SCENE_ALIASES", "ADAPTER_MODULES",
    "DEFAULT_THRESHOLD", "estimate_tokens", "skills_flag_raw", "skills_enabled", "enabled_scenes",
    "candidate_dirs", "load_skills", "reload_skills", "skills_info",
    "set_router_adapter", "get_router_adapter", "normalize_task", "task_request", "invoke_task",
    "compose_skill_prompt", "router_text", "route_task", "router_messages", "rule_route",
    "normalize_route", "merge_route", "skill_meta", "task_for", "scene_tools", "tool_allowed",
    "build_plan", "build_mcp_scene_prompt", "public_route", "public_info", "list_prompts", "get_prompt",
]
