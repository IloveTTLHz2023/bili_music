# -*- coding: utf-8 -*-
"""mood_playlist_api.py —— W52 情绪/场景歌单 + 审美预设 + 深层设置目录（纯标准库单文件，可直接复制到 bili_music/）。

定位
----
解决「控制台/MCP 完不成复杂或模糊需求」的后端能力层：
  1) 情绪/场景歌单（search_songs / create_mood_playlist）：只读 library.json 曲库 + play_history.db 播放历史，
     把「我今天心情很亢奋，给我一个歌单，想听阿梓的歌和没听过的 AI 翻唱」这类原话解析成 歌手/未听过/AI翻唱/氛围/数量，
     组合打分后返回曲目列表 + 每首入选理由 + 说明（本地找到 N 首 / 在线候选 / 放宽建议）；apply=true 时经 UI 指令桥
     动作 playlist_apply 把歌单写入播放队列并播放首曲（队列替换由前端既有 __bmMain.replaceQueuePlay 执行）。
  2) 审美模糊指令（style_mood）：把「五彩斑斓的黑」「赛博朋克」「温柔治愈」「古风」等感受映射为一组既有 UI 桥动作
     （主题/亮暗/舞台布局/自动强度/外观/特效/歌词特效），逐条校验后入队并回传每项变更（前端 #bmUiBridgeJs 执行）。
  3) 深层设置目录（settings_catalog / apply_setting）：中文名/别名/当前值(只读 ui_prefs.json)/取值/怎么调，大模型先搜再调；
     只允许目录内白名单项（ui 命令 或 既有 ui_prefs 白名单键），未知 id 直接拒绝。
  4) 曲库统计（library_facets）：文件夹/UP/分类/派生标签计数 + 关键词命中（阿梓/AI翻唱/翻唱/古风/戏腔…）+ 已听/未听。

路由（由 app.py 2 处小补丁挂接，见 patches.json；POST 路由仅本机回环 + 同源 Origin）：
  GET  /api/mood/ping                  → 版本/数据源状态
  GET  /api/mood/facets?top=15         → library_facets
  GET  /api/mood/search?query=&...     → search_songs（兼容 POST /api/mood/search）
  GET  /api/mood/settings?q=&group=    → settings_catalog
  GET  /api/mood/style/presets         → 审美预设清单（不含执行）
  POST /api/mood/playlist              → create_mood_playlist（apply=true 时入队 playlist_apply）
  POST /api/mood/style/apply           → style_mood（apply=true 时入队多条 UI 动作）
  POST /api/mood/settings/apply        → apply_setting（ui 命令 或 白名单 ui_prefs 键）

安全
  - 只读：library.json（只取白名单字段，不含 cookie）、play_history.db（sqlite URI mode=ro）、ui_prefs.json（只读当前值）。
  - 写：仅经 ui_bridge_api 入队到既有 UI 指令桥（前端执行并回写结果）；ui_prefs 写入仅限目录内既有白名单键且值校验同 MCP set_ui_pref。
  - 不写曲库/账号/歌词/播放记录；不联网（online=true 时可选调用本地 search_online，失败降级为说明）。
  - 审计：UI 命令走 ui_bridge_api 自带审计（ui_commands.jsonl）；本模块不落盘。
  - 测试隔离：BM_MOOD_LIBRARY / BM_MOOD_PLAYLOG_DB / BM_MOOD_UI_PREFS 可覆盖数据路径；
    _UI_DISPATCH / _PREF_WRITER 为测试钩子（仅内存替换）。
"""
import hashlib
import json
import os
import random
import re
import sqlite3
import threading
import time
import urllib.parse

VERSION = "w64-mood-playlist-1.3.0"  # W64：+情绪设置（手动/自动情绪·只推没听过·排除收藏夹·大模型参与）· 每次生成不同（nonce/排除上一份/轮换搜索词）
_MOD_DIR = os.path.dirname(os.path.abspath(__file__))

MAX_LIMIT = 30
DEFAULT_LIMIT = 10
MAX_KEYS_APPLY = 50
MAX_QUERY_LEN = 80


# ===========================================================================
# 1. 数据路径与只读加载
# ===========================================================================
def _data_dir():
    env = str(os.environ.get("BM_ASSISTANT_DATA_DIR") or "").strip()
    if env and os.path.isdir(env):
        return env
    return _MOD_DIR


def _library_path():
    p = str(os.environ.get("BM_MOOD_LIBRARY") or "").strip()
    return p or os.path.join(_data_dir(), "library.json")


def _playlog_path():
    p = str(os.environ.get("BM_MOOD_PLAYLOG_DB") or "").strip()
    return p or os.path.join(_data_dir(), "play_history.db")


def _prefs_path():
    p = str(os.environ.get("BM_MOOD_UI_PREFS") or "").strip()
    return p or os.path.join(_data_dir(), "ui_prefs.json")


def _clip(s, n):
    s = "" if s is None else str(s)
    s = s.replace("\r", " ").replace("\n", " ").strip()
    return s[:n]


_LIB_LOCK = threading.RLock()
_LIB = {"path": "", "mtime": 0.0, "items": [], "by_key": {}, "uppers": {}, "total": 0}


def _load_library():
    """只读 library.json（按 mtime 缓存），仅保留白名单字段，绝不保留 cookie 等敏感字段。"""
    path = _library_path()
    try:
        mt = os.path.getmtime(path)
    except Exception:
        return _LIB
    with _LIB_LOCK:
        if _LIB["path"] == path and _LIB["mtime"] == mt and _LIB["items"]:
            return _LIB
        items, by_key, uppers = [], {}, {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                lib = json.load(f)
            seq = lib.get("items") if isinstance(lib, dict) else (lib if isinstance(lib, list) else [])
            for it in seq or []:
                if not isinstance(it, dict):
                    continue
                key = str(it.get("key") or it.get("bvid") or "")
                title = _clip(it.get("title") or "", 200)
                if not key or not title:
                    continue
                upper = _clip(it.get("upper") or "", 80)
                try:
                    dur = max(0, int(float(it.get("duration") or 0)))
                except Exception:
                    dur = 0
                rec = {
                    "key": key, "bvid": str(it.get("bvid") or key), "title": title, "upper": upper,
                    "duration": dur, "folder": _clip(it.get("folder_name") or "", 40),
                    "tname": _clip(it.get("tname") or it.get("tname_v2") or "", 24),
                    "cat": _clip(it.get("cat") or "", 12),
                    "desc": _clip(it.get("desc") or "", 600),
                }
                rec["_blob"] = (rec["title"] + " " + rec["upper"] + " " + rec["tname"] + " " + rec["folder"]
                                + " " + rec["cat"] + " " + rec["desc"]).lower()
                rec["_title_l"] = rec["title"].lower()
                rec["_upper_l"] = upper.lower()
                rec["_desc_l"] = rec["desc"].lower()
                items.append(rec)
                if key not in by_key:
                    by_key[key] = rec
                if upper:
                    uppers[upper] = uppers.get(upper, 0) + 1
        except Exception:
            pass
        _LIB["path"], _LIB["mtime"], _LIB["items"], _LIB["by_key"], _LIB["uppers"], _LIB["total"] = (
            path, mt, items, by_key, uppers, len(items))
        return _LIB


_HIST_LOCK = threading.RLock()
_HIST = {"path": "", "mtime": 0.0, "by_bvid": {}, "genre_counts": {}, "acts": {}, "total": 0}


def _load_history():
    """只读 play_history.db（sqlite URI mode=ro）。返回 {by_bvid: {plays,last,srcs,title,upper,acts}}。"""
    path = _playlog_path()
    try:
        mt = os.path.getmtime(path)
    except Exception:
        return _HIST
    with _HIST_LOCK:
        if _HIST["path"] == path and _HIST["mtime"] == mt and _HIST["by_bvid"]:
            return _HIST
        by_bvid, genre_counts, acts = {}, {}, {}
        total = 0
        try:
            uri = "file:" + urllib.parse.quote(path.replace("\\", "/"), safe="/:") + "?mode=ro"
            con = sqlite3.connect(uri, uri=True, timeout=5)
            try:
                cur = con.cursor()
                for bvid, act, c, cnt in cur.execute(
                        "SELECT bvid, act, COUNT(*), COUNT(*) FROM events GROUP BY bvid, act"):
                    total += int(cnt or 0)
                    acts[act] = acts.get(act, 0) + int(cnt or 0)
                    if act != "play":
                        rec = by_bvid.get(bvid) or {}
                        rec.setdefault("acts", [])
                        if act not in rec["acts"]:
                            rec["acts"].append(act)
                        by_bvid[bvid] = rec
                for bvid, c, mt_, src, title, upper in cur.execute(
                        "SELECT bvid, COUNT(*) c, MAX(ts), MAX(src), MAX(title), MAX(upper) FROM events "
                        "WHERE act='play' GROUP BY bvid"):
                    rec = by_bvid.get(bvid) or {}
                    rec.update({"plays": int(c or 0), "last": int(mt_ or 0), "srcs": [src] if src else [],
                                "title": _clip(title or "", 120), "upper": _clip(upper or "", 60)})
                    by_bvid[bvid] = rec
                for src, c in cur.execute("SELECT src, COUNT(*) FROM events WHERE act='play' AND src<>'' GROUP BY src"):
                    genre_counts[str(src)] = int(c or 0)
            finally:
                con.close()
        except Exception:
            pass
        _HIST["path"], _HIST["mtime"], _HIST["by_bvid"], _HIST["genre_counts"], _HIST["acts"], _HIST["total"] = (
            path, mt, by_bvid, genre_counts, acts, total)
        return _HIST


_PREF_LOCK = threading.RLock()
_PREF_CACHE = {"path": "", "mtime": 0.0, "data": {}}


def _load_prefs():
    """只读 ui_prefs.json 当前值（字符串原样，_pref_value 解码）。"""
    path = _prefs_path()
    try:
        mt = os.path.getmtime(path)
    except Exception:
        return {}
    with _PREF_LOCK:
        if _PREF_CACHE["path"] == path and _PREF_CACHE["mtime"] == mt:
            return _PREF_CACHE["data"]
        data = {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                data = d
        except Exception:
            data = {}
        _PREF_CACHE["path"], _PREF_CACHE["mtime"], _PREF_CACHE["data"] = path, mt, data
        return data


def _decode_pref(raw):
    """ui_prefs.json 的值多为 JSON 字符串（如 "\\"mood\\"" / "true" / "1"），解码为 Python 值。"""
    if not isinstance(raw, str):
        return raw
    s = raw.strip()
    try:
        v = json.loads(s)
    except Exception:
        return s
    if isinstance(v, str) and v.startswith("{") :
        try:
            return json.loads(v)
        except Exception:
            return v
    return v


def _pref_value(key):
    d = _load_prefs()
    if key not in d:
        return None
    return _decode_pref(d[key])


def _pref_path_value(key, *subkeys):
    v = _pref_value(key)
    for sk in subkeys:
        if not isinstance(v, dict):
            return None
        v = v.get(sk)
    return v


# ===========================================================================
# 2. 标签派生（曲库没有 tags 字段 → 从 title/upper/desc/tname/folder/cat 派生）
# ===========================================================================
_RE_AI_STRONG = re.compile(r"(?i)(ai\s*翻唱|ai翻唱|sovits|so-vits|so\s*vits|svc翻唱)")
_RE_AI_BRACKET = re.compile(r"(?i)(?:【|\[|/|丨|\|)\s*ai(?:[.\s·]?[\u4e00-\u9fffA-Za-z]{0,10})?(?:】|\])")
_RE_AI_PREFIX = re.compile(r"(?i)(?:^|[\s【\[（(])ai\s?[\u4e00-\u9fff]{1,6}翻唱")
_RE_AI_MV = re.compile(r"(?i)ai\s*mv\s*大赛|ai\s*音乐")

TAG_RULES = (
    ("古风", ("古风", "国风", "戏腔", "中国风", "民乐", "古筝", "琵琶", "仙侠", "江湖", "水墨", "汉服")),
    ("戏腔", ("戏腔",)),
    ("电音/DJ", ("dj", "电音", "edm", "remix", "蹦迪", "phonk", "funk", "串烧", "打碟", "舞曲", "mashup", "电音版")),
    ("高燃/战歌", ("高燃", "战歌", "热血", "炸裂", "爆燃", "超燃", "燃曲", "燃向", "史诗", "battle", "战斗", "开战", "觉醒", "主题曲")),
    ("抒情/治愈", ("抒情", "治愈", "疗愈", "温柔", "舒缓", "轻音乐", "慢歌", "纯享", "清唱", "空灵", "温暖", "陪伴", "哄睡", "助眠", "睡前", "安静")),
    ("甜/元气", ("甜", "可爱", "元气", "萌", "恋爱", "少女", "kawaii", "洗脑", "魔性", "欢乐", "心动", "初恋", "告白")),
    ("伤感/emo", ("伤感", "emo", "催泪", "失恋", "孤独", "深夜", "遗憾", "难过", "泪", "破碎", "致郁")),
    ("二次元/ACG", ("二次元", "动漫", "acg", "日语", "vocaloid", "utau", "初音", "番剧", "anime", "jojo", "原神", "崩坏", "明日方舟", "fgo")),
    ("纯音乐/演奏", ("纯音乐", "演奏", "钢琴", "小提琴", "吉他", "独奏", "bgm", "器乐", "instrumental", "八音盒", "古筝", "二胡", "笛", "箫", "交响", "钢琴曲", "翻奏")),
    ("说唱", ("说唱", "rap", "hiphop", "hip-hop", "trap", "diss", "freestyle")),
    ("摇滚/乐队", ("摇滚", "rock", "乐队", "livehouse", "金属", "metal", "朋克", "punk", "吉他solo")),
    ("怀旧/经典", ("怀旧", "回忆", "童年", "经典", "老歌", "回忆杀", "千禧", "复古", "粤语", "港风", "年代")),
    ("运动/燃脂", ("健身", "运动", "跑步", "燃脂", "workout", "健身房", "动感", "卡点", "节奏感", "帕梅拉")),
    ("专注/学习", ("专注", "学习", "工作", "刷题", "背书", "写作业", "focus", "study", "白噪音", "图书馆")),
    ("通勤/旅途", ("通勤", "开车", "路上", "堵车", "旅途", "旅行", "自驾")),
    ("现场/Live", ("live", "现场", "演唱会", "音乐节", "录音棚")),
)

_TUTORIAL_HINTS = ("教程", "教学", "手把手", "整合包", "怎么接电", "房车")


def _is_tutorial(it):
    t = it.get("title") or ""
    if it.get("folder") == "课":
        return True
    tl = t.lower()
    return any(h in t for h in _TUTORIAL_HINTS) or any(h in tl for h in ("教程", "tutorial"))


def derive_tags(it):
    """从单曲白名单字段派生标签：AI翻唱 / 翻唱 / 古风 …（用于检索、筛选与可解释理由）。"""
    tags = []
    blob = it.get("_blob") or ""
    title = it.get("title") or ""
    tl = it.get("_title_l") or ""
    dl = it.get("_desc_l") or ""
    tutorial = _is_tutorial(it)
    cat = it.get("cat") or ""
    tname = it.get("tname") or ""
    ai = bool(_RE_AI_STRONG.search(blob) or _RE_AI_BRACKET.search(title) or _RE_AI_PREFIX.search(title)
              or _RE_AI_MV.search(blob) or cat == "music/AI音乐") and not tutorial
    if ai:
        tags.append("AI翻唱")
    if ai or ((not tutorial) and (tname == "翻唱" or "翻唱" in blob or it.get("folder") == "翻唱")):
        tags.append("翻唱")  # AI 翻唱也是翻唱（AI翻唱 ⊂ 翻唱）
    for tag, kws in TAG_RULES:
        hit = False
        for kw in kws:
            if kw in tl or kw in it.get("tname", "") or kw in it.get("folder", ""):
                hit = True
                break
            if kw in dl and len(kw) >= 2:
                hit = True
                break
        if hit:
            tags.append(tag)
    if tutorial:
        tags.append("教程/非曲目")
    return tags


def _is_music(it):
    cat = it.get("cat") or ""
    if cat == "music":
        return True
    if it.get("tname") in ("翻唱", "音乐综合", "AI音乐", "演奏", "VOCALOID·UTAU", "原创音乐", "MV", "音乐现场", "电台", "乐评盘点"):
        return True
    return cat == "likely"


def _listen_auto_ok(it, entry="mood"):
    """自动情绪歌单内容筛选 gate：委托 listening_suitability（BM_LISTENING_FILTER=0 回退、异常放行）。"""
    try:
        import listening_suitability as _ls
        return bool(_ls.allow_auto(it, entry=entry))
    except Exception:
        return True


def _dur_text(sec):
    try:
        sec = int(sec or 0)
    except Exception:
        sec = 0
    if sec <= 0:
        return ""
    if sec < 60:
        return "%d秒" % sec
    m, s = divmod(sec, 60)
    if m < 60:
        return "%d:%02d" % (m, s)
    h, m = divmod(m, 60)
    return "%d:%02d:%02d" % (h, m, s)


# ===========================================================================
# 3. 情绪/场景画像（mood → 关键词/负向词/时长/历史主题）
# ===========================================================================
MOOD_PROFILES = (
    {
        "id": "excited", "label": "亢奋", "energy": "high",
        "aliases": ("亢奋", "兴奋", "激动", "嗨", "high", "high起来", "上头", "热起来", "来劲", "精神", "躁", "燃起来", "打了鸡血", "蹦迪", "party", "派对", "炸场", "热闹"),
        "keywords": ("高燃", "战歌", "电音", "dj", "edm", "remix", "热血", "炸裂", "爆燃", "超燃", "摇滚", "rock", "快节奏", "劲爆", "打碟", "蹦迪", "phonk", "funk", "串烧", "串烧", "卡点", "动感", "节奏感", "嗨", "高能", "主题曲", "op", "battle", "史诗"),
        "negative": ("助眠", "睡前", "安眠", "白噪音", "轻音乐", "钢琴曲", "纯享", "失眠"),
        "min_duration": 45, "max_duration": 1200,
        "genres": ("高燃战歌", "电子电音", "说唱律动", "日语 ACG", "运动燃脂", "游戏电竞", "甜系元气", "乐队现场"),
        "visual_hint": "hype",
    },
    {
        "id": "relaxed", "label": "放松/安静", "energy": "low",
        "aliases": ("放松", "安静", "舒缓", "轻松", "平静", "摸鱼", "发呆", "休息", "治愈", "chill", "惬意", "柔和", "慢一点", "静下来"),
        "keywords": ("治愈", "安静", "舒缓", "轻音乐", "轻快", "抒情", "温柔", "纯音乐", "民谣", "吉他", "钢琴", "lofi", "lo-fi", "空灵", "温暖", "慢歌", "纯享", "清唱", "acoustic", "轻音乐", "放松"),
        "negative": ("dj", "电音", "炸裂", "蹦迪", "说唱", "重金属", "高燃", "战歌", "怒吼"),
        "min_duration": 60, "max_duration": 900,
        "genres": ("空灵治愈", "学习专注", "睡前助眠", "雨天氛围", "深夜 emo", "甜系元气", "古风国风"),
        "visual_hint": "soft_heal",
    },
    {
        "id": "emo", "label": "深夜 emo/伤感", "energy": "low",
        "aliases": ("emo", "难过", "伤心", "失恋", "emo了", "伤感", "低落", "孤独", "想哭", "心碎", "深夜", "失眠", "丧", "致郁", "遗憾"),
        "keywords": ("抒情", "伤感", "催泪", "失恋", "慢歌", "情歌", "深夜", "孤独", "遗憾", "温柔", "纯享", "live", "泪", "破碎", "心碎", "emo", "伤感"),
        "negative": ("dj", "电音", "蹦迪", "欢乐", "洗脑", "魔性", "高燃", "战歌", "搞笑", "鬼畜"),
        "min_duration": 60, "max_duration": 900,
        "genres": ("深夜 emo", "空灵治愈", "怀旧回忆杀", "睡前助眠", "雨天氛围"),
        "visual_hint": "midnight_emo",
    },
    {
        "id": "sweet", "label": "甜/元气", "energy": "mid",
        "aliases": ("开心", "快乐", "高兴", "甜", "甜甜", "元气", "可爱", "少女心", "心情好", "愉快", "萌萌", "心动", "恋爱"),
        "keywords": ("甜", "可爱", "元气", "萌", "恋爱", "少女", "kawaii", "洗脑", "魔性", "欢乐", "心动", "初恋", "告白", "轻快", "甜歌"),
        "negative": ("伤感", "emo", "催泪", "失恋", "孤独", "重金属", "致郁"),
        "min_duration": 45, "max_duration": 900,
        "genres": ("甜系元气", "每日推荐", "日语 ACG", "韩系 Kpop"),
        "visual_hint": "sweet_pink",
    },
    {
        "id": "guofeng", "label": "古风/国风", "energy": "mid",
        "aliases": ("古风", "国风", "中国风", "戏腔", "古风歌", "仙侠", "江湖", "水墨", "汉服"),
        "keywords": ("古风", "国风", "戏腔", "中国风", "民乐", "古筝", "琵琶", "仙侠", "江湖", "水墨", "汉服", "辞", "相思", "长安", "明月"),
        "negative": ("电音", "dj", "英文", "kpop"),
        "min_duration": 60, "max_duration": 1800,
        "genres": ("古风国风",),
        "visual_hint": "guofeng_ink",
    },
    {
        "id": "focus", "label": "专注/学习", "energy": "low",
        "aliases": ("专注", "学习", "工作", "写作业", "刷题", "看书", "办公", "背书", "study", "focus", "码代码", "写代码"),
        "keywords": ("纯音乐", "钢琴", "轻音乐", "白噪音", "bgm", "器乐", "学习", "专注", "轻快", "治愈", "安静", "无人声", "纯音乐"),
        "negative": ("dj", "电音", "说唱", "喊麦", "蹦迪", "高燃", "魔性", "洗脑"),
        "min_duration": 60, "max_duration": 3600,
        "genres": ("学习专注", "空灵治愈"),
        "visual_hint": "minimal_focus",
    },
    {
        "id": "sleep", "label": "助眠/睡前", "energy": "low",
        "aliases": ("助眠", "睡觉", "睡前", "哄睡", "催眠", "晚安", "入睡", "安眠"),
        "keywords": ("助眠", "睡前", "安眠", "哄睡", "雨声", "白噪音", "轻音乐", "钢琴", "空灵", "温暖", "纯音乐", "放松"),
        "negative": ("dj", "电音", "说唱", "高燃", "战歌", "炸裂", "蹦迪", "魔性"),
        "min_duration": 60, "max_duration": 7200,
        "genres": ("睡前助眠", "空灵治愈", "雨天氛围"),
        "visual_hint": "minimal_focus",
    },
    {
        "id": "nostalgia", "label": "怀旧/回忆", "energy": "mid",
        "aliases": ("怀旧", "回忆", "童年", "老歌", "经典", "年代感", "复古", "回忆杀", "想当年", "青春"),
        "keywords": ("怀旧", "回忆", "童年", "经典", "老歌", "回忆杀", "千禧", "复古", "年代", "粤语", "港风", "青春"),
        "negative": ("新歌",),
        "min_duration": 60, "max_duration": 1200,
        "genres": ("怀旧回忆杀", "粤语经典"),
        "visual_hint": "retro_warm",
    },
    {
        "id": "anime", "label": "二次元/ACG", "energy": "mid",
        "aliases": ("二次元", "动漫", "acg", "日语", "日文", "番剧", "op", "ed", "v家", "术曲", "虚拟主播", "vup"),
        "keywords": ("二次元", "动漫", "acg", "日语", "vocaloid", "utau", "初音", "番剧", "anime", "jojo", "原神", "崩坏", "明日方舟", "fgo", "op", "ed"),
        "negative": (),
        "min_duration": 45, "max_duration": 1200,
        "genres": ("日语 ACG",),
        "visual_hint": "cyberpunk",
    },
    {
        "id": "instrumental", "label": "纯音乐/演奏", "energy": "low",
        "aliases": ("纯音乐", "演奏", "钢琴", "钢琴曲", "小提琴", "吉他", "器乐", "bgm", "轻音乐", "八音盒", "古筝", "独奏"),
        "keywords": ("纯音乐", "演奏", "钢琴", "小提琴", "吉他", "独奏", "bgm", "器乐", "instrumental", "八音盒", "古筝", "二胡", "笛", "箫", "交响", "翻奏"),
        "negative": ("翻唱", "说唱", "dj", "dj版"),
        "min_duration": 45, "max_duration": 3600,
        "genres": ("空灵治愈", "学习专注"),
        "visual_hint": "minimal_focus",
    },
    {
        "id": "rock", "label": "摇滚/乐队", "energy": "high",
        "aliases": ("摇滚", "乐队", "live", "livehouse", "金属", "朋克", "现场", "电吉他", "rock"),
        "keywords": ("摇滚", "rock", "乐队", "livehouse", "金属", "metal", "朋克", "punk", "吉他solo", "现场", "live"),
        "negative": ("助眠", "睡前", "轻音乐"),
        "min_duration": 60, "max_duration": 1200,
        "genres": ("乐队现场", "高燃战歌"),
        "visual_hint": "hype",
    },
    {
        "id": "rap", "label": "说唱", "energy": "high",
        "aliases": ("说唱", "rap", "hiphop", "嘻哈", "trap", "diss", "freestyle"),
        "keywords": ("说唱", "rap", "hiphop", "hip-hop", "trap", "diss", "freestyle", "beat"),
        "negative": (),
        "min_duration": 45, "max_duration": 900,
        "genres": ("说唱律动",),
        "visual_hint": "hype",
    },
    {
        "id": "workout", "label": "运动/燃脂", "energy": "high",
        "aliases": ("运动", "健身", "跑步", "燃脂", "撸铁", "锻炼", "workout", "健身房", "晨跑", "夜跑"),
        "keywords": ("健身", "运动", "跑步", "燃脂", "workout", "健身房", "动感", "卡点", "节奏感", "高能", "快节奏", "电音", "dj", "phonk", "remix"),
        "negative": ("助眠", "睡前", "轻音乐", "慢歌"),
        "min_duration": 45, "max_duration": 1200,
        "genres": ("运动燃脂", "电子电音", "高燃战歌"),
        "visual_hint": "hype",
    },
    {
        "id": "commute", "label": "通勤/在路上", "energy": "mid",
        "aliases": ("通勤", "开车", "上班路", "路上", "地铁", "公交", "堵车", "旅途", "旅行", "自驾"),
        "keywords": ("通勤", "开车", "路上", "旅途", "旅行", "轻快", "动感", "citypop", "日语", "电音", "甜", "元气"),
        "negative": ("助眠", "睡前", "催眠"),
        "min_duration": 60, "max_duration": 1200,
        "genres": ("通勤在路上", "每日推荐", "日语 ACG", "甜系元气"),
        "visual_hint": "ocean_breeze",
    },
    {
        "id": "heal", "label": "治愈/温暖", "energy": "low",
        "aliases": ("治愈", "温暖", "被安慰", "抱抱", "平静下来", "疗愈", "暖心"),
        "keywords": ("治愈", "温暖", "疗愈", "温柔", "抒情", "轻音乐", "空灵", "陪伴", "纯享", "清唱", "钢琴", "吉他"),
        "negative": ("dj", "电音", "说唱", "高燃", "炸裂"),
        "min_duration": 60, "max_duration": 900,
        "genres": ("空灵治愈", "深夜 emo", "甜系元气"),
        "visual_hint": "soft_heal",
    },
)
MOOD_BY_ID = {m["id"]: m for m in MOOD_PROFILES}

# 显式标签别名（需求原话 → 派生标签名 / 关键词）
TAG_ALIASES = {
    "AI翻唱": ("ai翻唱", "ai 翻唱", "ai翻唱", "ai唱的", "ai歌手", "ai音乐", "ai cover", "ai翻唱版"),
    "翻唱": ("翻唱", "cover"),
    "古风": ("古风", "国风", "中国风", "戏腔", "仙侠", "江湖"),
    "戏腔": ("戏腔",),
    "电音/DJ": ("电音", "dj", "edm", "remix", "蹦迪", "打碟", "phonk", "funk", "串烧"),
    "高燃/战歌": ("高燃", "战歌", "燃曲", "超燃", "热血"),
    "抒情/治愈": ("抒情", "治愈", "慢歌", "情歌", "轻音乐"),
    "甜/元气": ("甜歌", "甜歌", "元气", "可爱", "少女"),
    "伤感/emo": ("伤感", "emo", "催泪", "失恋"),
    "二次元/ACG": ("二次元", "动漫", "acg", "日语", "日文", "v家", "术曲"),
    "纯音乐/演奏": ("纯音乐", "演奏", "钢琴", "钢琴曲", "器乐", "bgm", "八音盒", "小提琴", "古筝"),
    "说唱": ("说唱", "rap", "hiphop", "嘻哈"),
    "摇滚/乐队": ("摇滚", "乐队", "rock", "livehouse"),
    "怀旧/经典": ("怀旧", "老歌", "经典", "回忆杀", "粤语", "港风", "复古"),
    "运动/燃脂": ("运动", "健身", "跑步", "燃脂", "workout"),
    "专注/学习": ("专注", "学习", "写作业", "刷题", "工作", "背书"),
    "通勤/旅途": ("通勤", "开车", "路上", "旅途", "旅行", "自驾"),
    "现场/Live": ("现场", "live", "演唱会", "音乐节", "录音室"),
}

# 歌手别名（用户口语/常见昵称 → 曲库检索变体）
ARTIST_ALIASES = {
    "阿梓": ("阿梓", "阿梓从小就很可爱", "梓宝", "梓歌", "精修梓", "AI阿梓"),
    "初华": ("初华", "AI初华", "三角初华"),
    "高松灯": ("高松灯", "tomorin", "灯宝", "AI高松灯"),
    "爱音": ("爱音", "AI爱音", "千早爱音"),
    "东雪莲": ("东雪莲", "東雪蓮", "东洋雪莲"),
}

_UNPLAYED_RE = re.compile(r"(没|未|不太|不怎么|没咋|没有)(怎么)?听过|没听过|没听过|未听过|新发现|没听|没听过")
_PLAYED_RE = re.compile(r"听过的|常听的|熟悉的|爱听的|以前听过|老听的")
_NEG_UNPLAYED_RE = re.compile(r"(没|未|不太|不怎么|没有)(怎么)?听过|没听过|未听过|没听|新歌")
_AI_RE = re.compile(r"(?i)(ai\s*翻唱|ai翻唱|ai唱的|ai歌手|ai音乐|ai的翻唱|ai\s*cover)")


def _norm_text(s):
    return _clip(s or "", 400)


def _extract_artist_from_text(text, uppers):
    t = text or ""
    tl = t.lower()
    for canon, variants in ARTIST_ALIASES.items():
        for v in variants:
            if v and v.lower() in tl:
                return canon, "alias"
    # 「想听 X 的歌 / X 的翻唱」
    m = re.search(r"(?:想听|要听|听听|来点|放点|听一下|听)\s*([^\s，,。.!！?？的]{1,12})\s*的", t)
    if m:
        cand = m.group(1).strip()
        # 排除把「没听过的」「好听的」等需求短语误当歌手
        bad = ("我", "你", "他", "她", "新", "老", "好听", "熟悉", "经典", "自己", "别人", "歌单", "歌")
        if cand and cand not in bad and not any(b in cand for b in ("听", "歌", "没", "未", "不", "首", "些", "点", "一下")):
            return cand, "pattern"
    # 曲库里出现 >=2 次的 UP 主名字直接命中
    hits = []
    for up, cnt in (uppers or {}).items():
        if cnt >= 2 and len(up) >= 2 and up.lower() in tl:
            hits.append((cnt, up))
    if hits:
        hits.sort(reverse=True)
        return hits[0][1], "upper"
    return "", ""


def _parse_request(mood, artist="", tags="", ai_cover=None, unplayed=None, limit=None, extra_text=""):
    text_all = " ".join(x for x in (str(mood or ""), str(extra_text or ""), str(tags or "")) if x)
    tl = text_all.lower()
    lib = _load_library()
    out = {"text": _norm_text(text_all), "moods": [], "primary_mood": None, "artist": "", "artist_src": "",
           "tags": [], "ai_cover": None, "unplayed": None, "limit": DEFAULT_LIMIT, "keywords": []}
    # 情绪
    scored = []
    for m in MOOD_PROFILES:
        hits = 0
        for a in m["aliases"]:
            if a and a.lower() in tl:
                hits += max(1, min(4, len(a)))
        if hits:
            scored.append((hits, m["id"]))
    scored.sort(reverse=True)
    out["moods"] = [x[1] for x in scored[:3]]
    out["primary_mood"] = scored[0][1] if scored else None
    # 显式标签
    tags_found = []
    for tag, aliases in TAG_ALIASES.items():
        for a in aliases:
            if a and a.lower() in tl:
                if tag not in tags_found:
                    tags_found.append(tag)
                break
    out["tags"] = tags_found
    # AI 翻唱
    if ai_cover is not None:
        out["ai_cover"] = bool(ai_cover)
    elif _AI_RE.search(text_all):
        out["ai_cover"] = True
    elif "AI翻唱" in tags_found:
        out["ai_cover"] = True
    # 未听过
    if unplayed is not None:
        out["unplayed"] = bool(unplayed)
    elif _NEG_UNPLAYED_RE.search(text_all):
        out["unplayed"] = True
    elif _PLAYED_RE.search(text_all) and "没" not in text_all:
        out["unplayed"] = False
    # 歌手
    art = str(artist or "").strip()
    if art:
        out["artist"], out["artist_src"] = art[:24], "arg"
    else:
        a2, src = _extract_artist_from_text(text_all, lib.get("uppers") or {})
        if a2:
            out["artist"], out["artist_src"] = a2[:24], src
    # 数量
    lim = None
    try:
        if limit not in (None, ""):
            lim = int(float(limit))
    except Exception:
        lim = None
    if lim is None:
        m = re.search(r"(\d{1,2})\s*(首|个|支|曲)", text_all)
        if m:
            try:
                lim = int(m.group(1))
            except Exception:
                lim = None
    if lim is None:
        lim = DEFAULT_LIMIT
    out["limit"] = max(1, min(MAX_LIMIT, lim))
    return out


# ===========================================================================
# 4. 曲目检索（search_songs）与曲库统计（library_facets）
# ===========================================================================
_SORT_KEYS = ("relevance", "short", "long", "plays")


def _artist_variants(artist):
    a = str(artist or "").strip()
    if not a:
        return []
    vs = []
    for v in ARTIST_ALIASES.get(a, ()):
        if v not in vs:
            vs.append(v)
    if a not in vs:
        vs.insert(0, a)
    return [v.lower() for v in vs]


def _match_artist(it, variants):
    """返回 (hit, score, field)。"""
    if not variants:
        return False, 0, ""
    title = it.get("_title_l") or ""
    upper = it.get("_upper_l") or ""
    desc = it.get("_desc_l") or ""
    best, field = 0, ""
    for v in variants:
        if not v:
            continue
        if upper == v:
            if 30 > best:
                best, field = 30, "upper"
        elif v in upper:
            if 26 > best:
                best, field = 26, "upper"
        if v in title:
            if 24 > best:
                best, field = 24, "title"
        if v in desc and len(v) >= 2:
            if 14 > best:
                best, field = 14, "desc"
    return (best > 0), best, field


def _match_tag(it, tag, derived=None):
    """标签命中 = 派生标签（derive_tags）包含该标签；与 facets / 歌单同一口径，避免 upper 等无关字段误命中。"""
    d = derived if derived is not None else derive_tags(it)
    return tag in d


def _match_tag_alias_text(it, tag):
    """自由词兜底：标签别名出现在标题/简介/分区/文件夹（不含 UP 名）也算命中（如搜「国风」「戏腔」）。"""
    hay = (it.get("_title_l") or "") + " " + (it.get("_desc_l") or "") + " " + (it.get("tname") or "").lower() + " " + (it.get("folder") or "").lower()
    for kw in TAG_ALIASES.get(tag, (tag,)):
        if kw and len(kw) >= 2 and kw.lower() in hay:
            return True
    return False


def _history_for(it, hist):
    bv = hist.get("by_bvid") or {}
    rec = bv.get(it.get("bvid") or "") or bv.get(it.get("key") or "") or {}
    return rec


def search_songs(query="", artist="", tag="", cover="any", unplayed=None, min_duration=None,
                 max_duration=None, folder="", limit=DEFAULT_LIMIT, sort="relevance", non_music=False):
    """按关键词/歌手/标签/翻唱类型/是否听过/时长/文件夹检索本地曲库（只读）。"""
    lib = _load_library()
    hist = _load_history()
    items = lib.get("items") or []
    if not items:
        return {"ok": False, "error": "library_unavailable", "data_source": _library_path(),
                "hint": "曲库 library.json 不存在或为空（只读）；请确认数据目录", "items": [], "count": 0, "total_matched": 0}
    q = _clip(query or "", MAX_QUERY_LEN).lower()
    tokens = [t for t in re.split(r"[\s,，。.!！?？、;；:：/|《》「」『』【】\[\]()（）\"'“”‘’~～]+", q) if t]
    art = _clip(artist or "", 24)
    variants = _artist_variants(art)
    cover = str(cover or "any").strip().lower()
    if cover in ("ai_cover", "ai翻唱", "ai"):
        cover = "ai"
    if cover in ("non_ai", "nonai", "human", "真人"):
        cover = "human"
    if cover not in ("any", "ai", "human"):
        return {"ok": False, "error": "invalid_cover", "hint": "cover 可选 any | ai | human"}
    up_flag = None
    if unplayed not in (None, ""):
        if isinstance(unplayed, bool):
            up_flag = unplayed
        elif str(unplayed).strip().lower() in ("1", "true", "yes", "on"):
            up_flag = True
        elif str(unplayed).strip().lower() in ("0", "false", "no", "off"):
            up_flag = False
        else:
            return {"ok": False, "error": "invalid_unplayed", "hint": "unplayed 可选 true/false"}
    lo = _num_arg(min_duration, 0, 86400)
    hi = _num_arg(max_duration, 0, 86400)
    fold = _clip(folder or "", 24).lower()
    try:
        lim = max(1, min(50, int(float(limit if limit not in (None, "") else DEFAULT_LIMIT))))
    except Exception:
        lim = DEFAULT_LIMIT
    sort = str(sort or "relevance").strip().lower()
    if sort not in _SORT_KEYS:
        sort = "relevance"
    tag_list = [t.strip() for t in re.split(r"[,，/|]+", str(tag or "")) if t.strip()][:6]
    if q:
        tag_list = list(dict.fromkeys(tag_list + [t for t in TAG_ALIASES if t.lower() in q or any(a in q for a in TAG_ALIASES[t])]))

    matched = []
    seen = set()
    for it in items:
        key = it.get("key") or ""
        if not key or key in seen:
            continue
        tutorial = _is_tutorial(it)
        if (not non_music) and (it.get("cat") == "invalid" or tutorial):
            continue
        tags = derive_tags(it)
        rec = _history_for(it, hist)
        plays = int(rec.get("plays") or 0)
        played = plays > 0
        ai = "AI翻唱" in tags
        if cover == "ai" and not ai:
            continue
        if cover == "human" and ai:
            continue
        if up_flag is True and played:
            continue
        if up_flag is False and not played:
            continue
        if lo is not None and (it.get("duration") or 0) < lo:
            continue
        if hi is not None and (it.get("duration") or 0) > hi:
            continue
        if fold and fold not in (it.get("folder") or "").lower():
            continue
        score = 0.0
        why = []
        if variants:
            ok_a, sa, fa = _match_artist(it, variants)
            if not ok_a:
                continue
            score += sa
            why.append({"upper": "歌手为「%s」" % it.get("upper"), "title": "标题含「%s」" % art, "desc": "简介含「%s」" % art}.get(fa, "歌手命中"))
        hard_ok = True
        for tg in tag_list:
            if _match_tag(it, tg, tags) or _match_tag_alias_text(it, tg):
                score += 8
                why.append("标签命中「%s」" % tg)
            else:
                hard_ok = False
                break
        if not hard_ok:
            continue
        if tokens:
            hit_any = False
            tscore = 0.0
            tkeys = []
            for tk in tokens[:8]:
                h = 0.0
                if tk in (it.get("_title_l") or ""):
                    h += 14
                    tkeys.append("标题")
                if tk in (it.get("_upper_l") or ""):
                    h += 10
                    tkeys.append("UP")
                if tk in (it.get("_desc_l") or ""):
                    h += 5
                    tkeys.append("简介")
                if tk in (it.get("tname") or "").lower() or tk in (it.get("folder") or "").lower():
                    h += 6
                    tkeys.append("分区")
                for tg in tags:
                    if tk in tg.lower():
                        h = max(h, 7.0)
                        tkeys.append("标签")
                        break
                if h > 0:
                    hit_any = True
                    tscore += h
            if not hit_any:
                score -= 12  # 允许弱匹配（例如只靠标签/歌手命中），但排序靠后
            else:
                score += tscore
                why.append("命中关键词「%s」(%s)" % (" ".join(tokens[:3]), "/".join(dict.fromkeys(tkeys))[:20]))
        if q and not tokens and q in (it.get("_title_l") or ""):
            score += 16
            why.append("标题含「%s」" % q)
        if not variants and not tag_list and not tokens and not q:
            # 纯筛选：按音乐性/热度
            score += 4 if _is_music(it) else 0
        if ai:
            why.append("AI翻唱")
        if played:
            why.append("听过 %d 次" % plays)
        else:
            why.append("未听过")
        if cover == "ai" and ai:
            score += 4
        if up_flag is True and not played:
            score += 6
        if up_flag is False and played:
            score += 2 + min(plays, 5)
        if _is_music(it):
            score += 6
        elif it.get("cat") == "likely":
            score += 2
        # 歌单/长合集不适合当单曲（短一点更像"歌"），但只轻度降权
        if (it.get("duration") or 0) > 1800:
            score -= 3
        if score <= 0 and (variants or tag_list or tokens):
            continue
        seen.add(key)
        matched.append({
            "key": key, "title": _clip(it.get("title"), 120), "upper": _clip(it.get("upper"), 40),
            "duration": it.get("duration") or 0, "duration_text": _dur_text(it.get("duration") or 0),
            "folder": it.get("folder") or "", "tname": it.get("tname") or "", "cat": it.get("cat") or "",
            "tags": tags, "is_ai_cover": ai, "is_cover": ("翻唱" in tags),
            "played": played, "play_count": plays,
            "last_played": _iso(rec.get("last")) if rec.get("last") else "",
            "genres": list(rec.get("srcs") or []),
            "score": round(score, 1), "match": why[:4],
        })
    total = len(matched)
    if sort == "short":
        matched.sort(key=lambda x: (x["duration"] or 10 ** 9, -x["score"], x["key"]))
    elif sort == "long":
        matched.sort(key=lambda x: (-(x["duration"] or 0), -x["score"], x["key"]))
    elif sort == "plays":
        matched.sort(key=lambda x: (-x["play_count"], -x["score"], x["key"]))
    else:
        matched.sort(key=lambda x: (-x["score"], x["play_count"], x["key"]))
    return {
        "ok": True, "count": min(len(matched), lim), "total_matched": total,
        "query": q, "artist": art, "tags": tag_list, "cover": cover,
        "unplayed": up_flag, "limit": lim, "sort": sort,
        "items": matched[:lim],
        "data_source": {"library": "library.json(只读)", "history": "play_history.db(只读)"},
        "note": "本地曲库检索（library.json + play_history.db 只读）；无网络请求。tags 为从标题/简介/分区/文件夹派生（曲库本身无 tags 字段）。",
    }


def _num_arg(v, lo, hi):
    if v is None or v == "" or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except Exception:
        return None
    if f != f:
        return None
    if lo is not None and f < lo:
        return None
    if hi is not None and f > hi:
        return None
    return f


def _iso(ts_ms):
    try:
        t = float(ts_ms) / 1000.0
        if t <= 1000:
            return ""
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))
    except Exception:
        return ""


FACET_KEYWORDS = ("阿梓", "AI翻唱", "AI阿梓", "翻唱", "古风", "戏腔", "电音", "DJ", "纯音乐", "钢琴", "日语", "二次元", "高燃", "emo", "甜", "说唱", "摇滚", "粤语", "live", "现场")


def library_facets(top=15):
    """曲库统计（只读）：文件夹/UP/分区/派生标签 + 关键词命中 + 已听/未听 + 播放历史主题分布。"""
    lib = _load_library()
    hist = _load_history()
    items = lib.get("items") or []
    if not items:
        return {"ok": False, "error": "library_unavailable", "hint": "曲库 library.json 不存在或为空（只读）"}
    try:
        n = max(1, min(50, int(float(top if top not in (None, "") else 15))))
    except Exception:
        n = 15
    folders, uppers, cats, tnames, tagc = {}, {}, {}, {}, {}
    played_cnt = 0
    total = 0
    music_cnt = 0
    for it in items:
        if not it.get("key"):
            continue
        total += 1
        rec = _history_for(it, hist)
        if int(rec.get("plays") or 0) > 0:
            played_cnt += 1
        if _is_music(it):
            music_cnt += 1
        folders[it.get("folder") or "(未分组)"] = folders.get(it.get("folder") or "(未分组)", 0) + 1
        if it.get("upper"):
            uppers[it["upper"]] = uppers.get(it["upper"], 0) + 1
        cats[it.get("cat") or ""] = cats.get(it.get("cat") or "", 0) + 1
        tn = it.get("tname") or "(无分区)"
        tnames[tn] = tnames.get(tn, 0) + 1
        for tg in derive_tags(it):
            tagc[tg] = tagc.get(tg, 0) + 1
    kwhits = []
    for kw in FACET_KEYWORDS:
        kl = kw.lower()
        tot = 0
        unpl = 0
        for it in items:
            if kl in (it.get("_blob") or ""):
                tot += 1
                rec = _history_for(it, hist)
                if not int(rec.get("plays") or 0):
                    unpl += 1
        kwhits.append({"kw": kw, "total": tot, "unplayed": unpl, "played": tot - unpl})

    def _top(d):
        return [{"name": k, "count": v} for k, v in sorted(d.items(), key=lambda x: (-x[1], str(x[0])))[:n]]

    return {
        "ok": True, "version": VERSION,
        "total": total, "music_like": music_cnt, "played": played_cnt, "unplayed": total - played_cnt,
        "folders": _top(folders), "uppers": _top(uppers), "cats": _top(cats), "tnames": _top(tnames),
        "tags": _top(tagc), "keywords": kwhits,
        "history": {"events_total": hist.get("total") or 0, "distinct_played": len(hist.get("by_bvid") or {}),
                    "acts": hist.get("acts") or {},
                    "genres": [{"name": k, "count": v} for k, v in sorted((hist.get("genre_counts") or {}).items(), key=lambda x: -x[1])[:n]]},
        "note": "只读统计：library.json + play_history.db；tags 为派生标签（曲库无 tags 字段）；keywords 命中=标题/UP/简介/分区/文件夹包含该词。",
    }


# ===========================================================================
# 5. 情绪/场景歌单（create_mood_playlist）
# ===========================================================================
# ===========================================================================
# 4b. W54：用户画像（get_user_taste）+ B 站搜索（search_bili）+ 本地歌单库写入 + 歌单应用（play_playlist）
#     只读：play_history.db / library.json / local_playlists.json / profiles/<mid>/*.json / cookie.txt(仅取 mid)
#     在线：复用本地 search_online（keyword_playlist_videos），带缓存/短超时/失败降级；不写曲库/账号
#     写：仅 save_playlist_to_library 写本地歌单库 local_playlists.json（与 app.load_local_playlists 同格式，原子写）
#     测试隔离：BM_MOOD_LOCAL_PLAYLISTS / BM_MOOD_PROFILES_DIR / BM_MOOD_COOKIE 可覆盖路径
# ===========================================================================
ONLINE_RATIO_NUM = 2   # 在线占比 2/5 = 40%
ONLINE_RATIO_DEN = 5

TAG_SEARCH_KW = {
    "高燃/战歌": ("高燃", "战歌"), "电音/DJ": ("电音", "dj"), "说唱": ("说唱",), "纯音乐/演奏": ("纯音乐", "钢琴"),
    "古风": ("古风", "国风"), "戏腔": ("戏腔",), "伤感/emo": ("伤感", "emo"), "抒情/治愈": ("治愈", "抒情"),
    "二次元/ACG": ("二次元", "日语"), "甜/元气": ("甜歌", "元气"), "摇滚/乐队": ("摇滚", "乐队"),
    "怀旧/经典": ("怀旧", "经典"), "运动/燃脂": ("运动", "燃脂"), "专注/学习": ("专注", "学习"),
    "通勤/旅途": ("通勤", "开车"), "现场/Live": ("现场", "live"), "AI翻唱": ("AI翻唱",), "翻唱": ("翻唱",),
}

GENRE_QUERY = {
    "高燃战歌": "高燃 战歌", "纯音乐钢琴": "纯音乐 钢琴", "说唱律动": "说唱", "古风国风": "古风",
    "电子电音": "电音", "日语 ACG": "日语 动漫", "甜系元气": "甜歌", "空灵治愈": "治愈 抒情",
    "学习专注": "专注 纯音乐", "睡前助眠": "助眠 轻音乐", "雨天氛围": "雨天 轻音乐",
    "深夜 emo": "伤感 emo", "怀旧回忆杀": "怀旧 经典", "粤语经典": "粤语 经典", "乐队现场": "乐队 现场",
    "运动燃脂": "运动 燃脂", "通勤在路上": "通勤 开车", "韩系 Kpop": "kpop", "游戏电竞": "高燃 战歌",
}

# W54：情绪 → B 站搜索关键词（实测：加「单曲」后缀能避开长合集，命中歌曲级视频更多）
MOOD_SEARCH_Q = {
    "excited": ("高燃 战歌", "电音 dj"), "relaxed": ("治愈 抒情", "轻音乐 纯音乐"), "emo": ("伤感 emo", "深夜 情歌"),
    "sweet": ("甜歌 元气", "恋爱 甜歌"), "guofeng": ("古风 戏腔", "国风 古风"), "focus": ("专注 纯音乐", "学习 轻音乐"),
    "sleep": ("助眠 轻音乐", "睡前 钢琴"), "nostalgia": ("怀旧 经典", "老歌 粤语"), "anime": ("二次元 日语", "动漫 歌曲"),
    "instrumental": ("纯音乐 钢琴", "轻音乐 纯音乐"), "rock": ("摇滚 乐队", "摇滚 现场"), "rap": ("说唱 歌曲", "说唱 律动"),
    "workout": ("高燃 战歌", "运动 燃脂"), "commute": ("通勤 开车", "轻快 日语"), "heal": ("治愈 抒情", "温暖 治愈"),
}


def _with_single(q):
    """B 站搜索关键词补「单曲」后缀（已有翻唱/单曲/歌曲/cover 等则不补），减少长合集/串烧命中。"""
    s = str(q or "").strip()
    if not s:
        return ""
    low = s.lower()
    if any(k in low for k in ("单曲", "歌曲", "翻唱", "cover", "现场", "live", "纯音乐", "钢琴", "轻音乐", "dj", "说唱")):
        return s
    return s + " 单曲"

_NON_GENRE_SRC = {"手动播放", "daily", "每日推荐", "搜索", "在线搜索", "收藏夹", "推荐", "每日推荐歌单", "默认列表", "上一次播放"}
_ONLINE_REJECT_HINTS = ("教程", "教学", "手把手", "零基础", "攻略", "解说", "实况", "测评", "评测", "开箱", "直播回放",
                        "直播录像", "录播", "reaction", "反应视频", "杂谈", "吐槽", "鬼畜", "搞笑", "沙雕", "整活",
                        "盘点", "排行榜", "模型配布", "建模", "混剪教程", "编曲教程", "乐理", "抽卡", "台词向")

_HOUR_BUCKETS = (("深夜 0-5 点", (0, 1, 2, 3, 4, 5)), ("上午 6-11 点", (6, 7, 8, 9, 10, 11)),
                 ("下午 12-17 点", (12, 13, 14, 15, 16, 17)), ("晚上 18-23 点", (18, 19, 20, 21, 22, 23)))

_LAST_PLAYLIST = {}
_LP_LOCK = threading.RLock()
# ---- W64：情绪歌单「每次重新生成不一样」+ 自动情绪 + 大模型参与 的进程内状态/钩子 ----
_LAST_AUTO_MOOD = {"id": ""}     # 上次自动/大模型选中的情绪 id（下次避开）
_LAST_GEN_KEYS = []              # 上次生成歌单的 keys（下次排到后面）
_GEN_LOCK = threading.RLock()
_MOOD_LLM_CALL = None            # 测试钩子：callable(messages, max_tokens, temperature, timeout) -> {"ok":..,"content":..,"provider":..,"model":..,"error":..}
_MOOD_LLM_TIMEOUT = 12.0         # 单次大模型调用超时（秒）；超时/不可用自动降级为系统行为标签
# 口味派生标签 → 适合的情绪 id（用于「自动」情绪选择时按行为标签加权）
_MOODS_FOR_TAG = {
    "高燃/战歌": ("excited", "rock", "workout"), "电音/DJ": ("excited", "workout"),
    "说唱": ("rap", "excited"), "古风": ("guofeng",), "戏腔": ("guofeng",),
    "伤感/emo": ("emo", "heal"), "抒情/治愈": ("heal", "relaxed", "emo"),
    "甜/元气": ("sweet",), "二次元/ACG": ("anime", "sweet"),
    "纯音乐/演奏": ("instrumental", "focus", "sleep"), "摇滚/乐队": ("rock", "excited"),
    "怀旧/经典": ("nostalgia",), "运动/燃脂": ("workout", "excited"),
    "专注/学习": ("focus", "instrumental"), "通勤/旅途": ("commute", "relaxed"),
    "现场/Live": ("rock",), "AI翻唱": ("anime", "sweet"), "翻唱": ("anime", "sweet", "nostalgia"),
}


def _local_playlists_path():
    p = str(os.environ.get("BM_MOOD_LOCAL_PLAYLISTS") or "").strip()
    if p:
        return p
    try:
        import paths as _paths  # type: ignore
        return os.path.join(_paths.dir("config"), "local_playlists.json")
    except Exception:
        return os.path.join(_data_dir(), "local_playlists.json")


def _profiles_root():
    p = str(os.environ.get("BM_MOOD_PROFILES_DIR") or "").strip()
    if p:
        return p
    try:
        import paths as _paths  # type: ignore
        return _paths.profiles_dir()
    except Exception:
        return os.path.join(_data_dir(), "profiles")


def _cookie_file():
    p = str(os.environ.get("BM_MOOD_COOKIE") or "").strip()
    return p or os.path.join(_data_dir(), "cookie.txt")


def _current_mid():
    """只读 cookie.txt 取 DedeUserID（不返回、不记录 Cookie 明文）。"""
    try:
        with open(_cookie_file(), "r", encoding="utf-8", errors="replace") as f:
            raw = f.read(8192).replace("\n", ";")
    except Exception:
        return 0
    m = re.search(r"(?:^|;\s*)DedeUserID=(\d+)", raw)
    return int(m.group(1)) if m else 0


def _to_int(v, default=0):
    try:
        if isinstance(v, bool):
            return default
        return int(float(v))
    except Exception:
        return default


def _post_flag(b, key, default):
    """POST body 布尔开关：缺省取 default；非法值也回落到 default。"""
    if not isinstance(b, dict) or key not in b or b.get(key) is None:
        return default
    v = _as_bool(b.get(key))
    return default if v is None else v


def _track_from_item(it):
    """把歌单条目/曲目归一成 local_playlists.json 的曲目结构（只保留白名单字段）。"""
    it = it if isinstance(it, dict) else {}
    key = _clip(it.get("key") or it.get("bvid") or "", 80)
    if not key:
        return None
    return {
        "key": key, "bvid": _clip(it.get("bvid") or key, 80), "aid": max(0, _to_int(it.get("aid"), 0)),
        "title": _clip(it.get("title") or key, 200), "cover": _clip(it.get("cover") or "", 500),
        "upper": _clip(it.get("upper") or "", 100), "duration": max(0, _to_int(it.get("duration"), 0)),
    }


def _lp_clean_tracks(raw, limit=500):
    out, seen = [], set()
    for t in (raw or []):
        if len(out) >= limit:
            break
        if isinstance(t, str):
            t = {"key": t}
        tr = _track_from_item(t) if isinstance(t, dict) else None
        if not tr or tr["key"] in seen:
            continue
        if not re.match(r"^[0-9A-Za-z_#\-\.]{1,80}$", tr["key"]):
            continue
        seen.add(tr["key"])
        out.append(tr)
    return out


def read_local_playlists():
    """只读本地歌单库 local_playlists.json（与 app.load_local_playlists 同结构：list[{id,name,createdAt,updatedAt,tracks}]）。"""
    path = _local_playlists_path()
    with _LP_LOCK:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return []
    if isinstance(data, dict):
        data = data.get("lists")
    out = []
    for pl in (data if isinstance(data, list) else [])[:200]:
        if not isinstance(pl, dict):
            continue
        out.append({
            "id": _clip(pl.get("id") or "", 60), "name": _clip(pl.get("name") or "未命名歌单", 80),
            "createdAt": _to_int(pl.get("createdAt"), 0), "updatedAt": _to_int(pl.get("updatedAt"), 0),
            "tracks": _lp_clean_tracks(pl.get("tracks") or []),
        })
    return out


# ---------------------------------------------------------------------------
# W60 写权限白名单（本地歌单库 local_playlists.json）
#   可写：情绪歌单（id 前缀 lp_mood_ 或名称以「情绪歌单」开头）—— 可新增、可原地更新
#   只读：用户自己的收藏夹 / 自建本地歌单（❤ 我喜欢 / 每日推荐快照 / 任意自建名）
#         可读取、可搜索、可播放、可入队；AI / MCP 不能删除、改名或增删曲目
# ---------------------------------------------------------------------------
MOOD_PL_ID_PREFIX = "lp_mood_"
MOOD_PL_NAME_PREFIX = "情绪歌单"
READONLY_PL_ERROR = "readonly_local_playlist"
READONLY_PL_REASON = (
    "AI / MCP 只对「情绪歌单」有写权限（id 前缀 lp_mood_ 或名称以「情绪歌单」开头，可新增可原地更新）；"
    "你自己的收藏夹歌单与自建本地歌单对 AI 一律只读：可以读取、搜索、播放、入队，但不能删除、改名或改动曲目。")
WRITABLE_PL_SCOPE = {
    "writable": ["情绪歌单（lp_mood_* / 名称以「情绪歌单」开头）"],
    "readonly": ["本地自建歌单", "❤ 我喜欢", "每日推荐快照", "其它用户歌单"]}


def pl_is_mood(pl):
    """这条本地歌单是否属于「情绪歌单」（AI 可写的那一类）。"""
    pl = pl if isinstance(pl, dict) else {}
    return (str(pl.get("id") or "").startswith(MOOD_PL_ID_PREFIX)
            or str(pl.get("name") or "").strip().startswith(MOOD_PL_NAME_PREFIX))


def pl_is_mood_target(playlist_id="", name=""):
    """写目标是否落在白名单内：给了 id 就按 id 判（同时允许名称兜底）；名称留空 = 新建情绪歌单。"""
    pid = str(playlist_id or "").strip()
    nm = str(name or "").strip()
    if pid:
        return pid.startswith(MOOD_PL_ID_PREFIX) or nm.startswith(MOOD_PL_NAME_PREFIX)
    return (not nm) or nm.startswith(MOOD_PL_NAME_PREFIX)


def readonly_playlist_denial(playlist_id="", name="", action="write"):
    """统一的只读拒绝结构体（ok=false + error + reason + write_scope），不写盘。"""
    return {"ok": False, "error": READONLY_PL_ERROR, "readonly": True, "action": _clip(action, 80),
            "target": {"id": _clip(playlist_id, 60), "name": _clip(name, 80)},
            "reason": READONLY_PL_REASON, "write_scope": WRITABLE_PL_SCOPE,
            "hint": "要留一份自己的，就让 AI 生成新的情绪歌单（create_mood_playlist，名称自动以「情绪歌单」开头）；"
                    "自建歌单 / ❤ 我喜欢 / 每日推荐快照的增删改请在播放器「列表 → 本地歌单」里手动操作。"}


def save_playlist_to_library(name="", tracks=None, playlist_id="", source="mood"):
    """把歌单写入本地歌单库 local_playlists.json（原子写）。
    W60 白名单：只允许写「情绪歌单」（lp_mood_* / 名称以「情绪歌单」开头）；同名情绪歌单原地更新，其它歌单原样保留；
    目标命中用户自建歌单（含按 id 指定）时返回 readonly_local_playlist，且不落盘。"""
    nm = _clip(name or "情绪歌单", 80)
    trs = _lp_clean_tracks(tracks or [])
    if not trs:
        return {"ok": False, "error": "empty_playlist", "hint": "歌单为空，未写入本地歌单库"}
    if not pl_is_mood_target(playlist_id=playlist_id, name=nm):
        return readonly_playlist_denial(playlist_id=playlist_id, name=nm, action="save_playlist_to_library")
    path = _local_playlists_path()
    now_ms = int(time.time() * 1000)
    pid_new = MOOD_PL_ID_PREFIX + ("%x" % now_ms) + "_" + os.urandom(3).hex()
    with _LP_LOCK:
        lists = read_local_playlists()
        target = None
        for pl in lists:
            if playlist_id and pl.get("id") == playlist_id:
                if not pl_is_mood(pl):
                    return readonly_playlist_denial(playlist_id=playlist_id, name=pl.get("name") or nm,
                                                    action="update_local_playlist")
                target = pl
                break
        if target is None:
            for pl in lists:
                if pl.get("name") == nm and pl_is_mood(pl):
                    target = pl
                    break

        updated = False
        if target is not None:
            target["tracks"] = trs
            target["name"] = nm
            target["updatedAt"] = now_ms
            pid = target["id"]
            updated = True
        else:
            pid = pid_new
            lists.insert(0, {"id": pid, "name": nm, "createdAt": now_ms, "updatedAt": now_ms, "tracks": trs})
        lists = lists[:200]
        try:
            d = os.path.dirname(path)
            if d and not os.path.isdir(d):
                os.makedirs(d, exist_ok=True)
            tmp = path + ".tmp.w54"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(lists, f, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, path)
        except Exception as e:
            return {"ok": False, "error": "save_failed", "detail": "%s: %s" % (type(e).__name__, str(e)[:80]), "path": _clip(path, 200)}
    return {"ok": True, "id": pid, "name": nm, "count": len(trs), "updated": updated, "path": _clip(path, 200)}


def _playlog_details():
    """只读 play_history.db（sqlite URI mode=ro）：时段分布 / 近 7 天 / 点赞·投币·收藏行为明细。"""
    path = _playlog_path()
    out = {"available": False, "hours": {}, "total_plays": 0, "distinct": 0, "first_ts": 0, "last_ts": 0,
           "recent_7d": 0, "acts": {}, "act_items": []}
    if not os.path.isfile(path):
        return out
    try:
        uri = "file:" + urllib.parse.quote(path.replace("\\", "/"), safe="/:") + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=5)
        try:
            cur = con.cursor()
            r = cur.execute("SELECT COUNT(*), COUNT(DISTINCT bvid), MIN(ts), MAX(ts) FROM events WHERE act='play'").fetchone() or (0, 0, 0, 0)
            out.update({"available": True, "total_plays": int(r[0] or 0), "distinct": int(r[1] or 0),
                        "first_ts": int(r[2] or 0), "last_ts": int(r[3] or 0)})
            for h, c in cur.execute("SELECT CAST(strftime('%H', ts/1000.0, 'unixepoch', 'localtime') AS INTEGER) h, COUNT(*) "
                                    "FROM events WHERE act='play' GROUP BY h"):
                try:
                    out["hours"][int(h)] = int(c or 0)
                except Exception:
                    pass
            for bvid, act, title, upper, dur, ts in cur.execute(
                    "SELECT bvid, act, MAX(title), MAX(upper), MAX(dur), MAX(ts) FROM events WHERE act<>'play' "
                    "GROUP BY bvid, act ORDER BY MAX(ts) DESC LIMIT 80"):
                out["acts"][act] = out["acts"].get(act, 0) + 1
                out["act_items"].append({"bvid": bvid, "act": act, "title": _clip(title or "", 100),
                                         "upper": _clip(upper or "", 60), "duration": int(dur or 0), "ts": int(ts or 0)})
            seven = int((time.time() - 7 * 86400) * 1000)
            out["recent_7d"] = int(cur.execute("SELECT COUNT(*) FROM events WHERE act='play' AND ts>=?", (seven,)).fetchone()[0] or 0)
        finally:
            con.close()
    except Exception as e:
        out["error"] = type(e).__name__
    return out


def _read_json_ro(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _musicish(v):
    """判断 B 站历史/稍后再看条目是否偏音乐（music_detect 可用则用，不可用按分区名/标题关键词）。"""
    if not isinstance(v, dict):
        return False
    try:
        import music_detect as md  # type: ignore
        r = md.score_music({"tid": v.get("tid") or 0, "tname": v.get("tname") or "", "title": v.get("title") or "",
                            "tag": v.get("tag") or "", "duration": v.get("duration") or 0})
        return bool(r.get("is_music") or r.get("is_likely"))
    except Exception:
        t = (str(v.get("title") or "") + " " + str(v.get("tag") or "")).lower()
        return any(k in t for k in ("音乐", "翻唱", "cover", "mv", "纯音乐", "歌曲", "演奏", "古风", "电音", "说唱"))


def _taste_account(mid):
    """读取已同步的 B 站账号资料（profiles/<mid>/history.json / watchlater.json / interactions.json）。"""
    if not mid:
        return {"available": False, "reason": "not_logged_in", "note": "未检测到 B 站登录 Cookie（DedeUserID），未使用账号数据"}
    d = os.path.join(_profiles_root(), str(int(mid)))
    if not os.path.isdir(d):
        return {"available": False, "reason": "no_profile_sync", "mid": int(mid),
                "note": "已登录但本地尚未同步该账号资料（设置 → 本地歌单资料架 → 同步播放历史 / 稍后再看）"}
    meta = _read_json_ro(os.path.join(d, "meta.json"), {}) or {}
    hist = _read_json_ro(os.path.join(d, "history.json"), {}) or {}
    wl = _read_json_ro(os.path.join(d, "watchlater.json"), {}) or {}
    inter = _read_json_ro(os.path.join(d, "interactions.json"), {}) or {}
    hist_items = hist.get("items") if isinstance(hist.get("items"), list) else []
    wl_items = wl.get("items") if isinstance(wl.get("items"), list) else []
    act_items = inter.get("items") if isinstance(inter.get("items"), list) else []
    if not (hist_items or wl_items or act_items):
        return {"available": False, "reason": "empty_profile", "mid": int(mid),
                "note": "本地资料架里该账号暂无历史/稍后再看/互动记录（尚未同步或未登录过）"}
    by_act = {}
    likes = []
    for x in reversed(act_items[-400:]):
        if not isinstance(x, dict) or not x.get("bvid"):
            continue
        a = str(x.get("action") or "")
        if a not in by_act:
            by_act[a] = {"action": a, "count": 0, "items": []}
        by_act[a]["count"] += 1
        if len(by_act[a]["items"]) < 12:
            by_act[a]["items"].append({"bvid": x.get("bvid"), "title": _clip(x.get("title") or "", 100),
                                       "upper": _clip(x.get("upper") or "", 60), "ts": int(x.get("ts") or 0)})
        if a in ("like", "coin", "fav") and len(likes) < 16:
            likes.append({"bvid": x.get("bvid"), "title": _clip(x.get("title") or "", 100),
                          "upper": _clip(x.get("upper") or "", 60), "action": a, "ts": int(x.get("ts") or 0)})
    hist_music = [v for v in hist_items if _musicish(v)]
    wl_music = [v for v in wl_items if _musicish(v)]
    return {
        "available": True, "mid": int(mid), "uname": _clip(meta.get("uname") or "", 40),
        "history_count": len(hist_items), "history_music_count": len(hist_music),
        "watchlater_count": len(wl_items), "watchlater_music_count": len(wl_music),
        "interactions_count": len(act_items), "interaction_actions": {k: v["count"] for k, v in by_act.items()},
        "liked_items": likes[:16], "interactions": by_act,
        "history_music": [{"bvid": v.get("bvid"), "title": _clip(v.get("title") or "", 100), "upper": _clip(v.get("author") or v.get("upper") or "", 60)} for v in hist_music[:16]],
        "watchlater_music": [{"bvid": v.get("bvid"), "title": _clip(v.get("title") or "", 100), "upper": _clip(v.get("author") or v.get("upper") or "", 60)} for v in wl_music[:16]],
        "synced_at": int(meta.get("hist_synced_at") or 0), "source": "profiles/%d" % int(mid),
        "note": "来自本机已同步的 B 站账号资料（历史/稍后再看/本机点赞·投币·收藏记录），只读",
    }


def get_user_taste(top=8, include_bili=True):
    """用户口味画像（只读本地）：播放足迹 + 点赞/投币/收藏 + 曲库派生标签 + 本地歌单 + 已同步的 B 站账号数据。
    输出：偏好曲风/UP/时长/常听时段/喜欢曲目 + 可直接用于 B 站搜索的 search_keywords；源不可用如实 available=false。"""
    top = max(3, min(20, _to_int(top, 8) or 8))
    lib = _load_library()
    hist = _load_history()
    plog = _playlog_details()
    items = lib.get("items") or []
    by_key = lib.get("by_key") or {}
    by_bvid = hist.get("by_bvid") or {}
    sources_ok = []
    notes = []

    # 1) 播放足迹：曲目/UP/主题/标签（权重 = 播放次数，点赞收藏投币加权）
    tag_w, tag_tr = {}, {}
    upper_w, upper_like = {}, {}
    genre_w = {}
    dur_acc, dur_n = [], 0
    played_tracks = 0
    for bvid, rec in by_bvid.items():
        plays = int(rec.get("plays") or 0)
        if plays <= 0 and not rec.get("acts"):
            continue
        if plays > 0:
            played_tracks += 1
        acts = rec.get("acts") or []
        liked = ("like" in acts) or ("fav" in acts)
        coined = "coin" in acts
        w = min(plays, 12) + (3 if liked else 0) + (1 if coined else 0)
        if w <= 0:
            w = 1
        li = by_key.get(bvid)
        up = (li.get("upper") if li else "") or rec.get("upper") or ""
        if up:
            upper_w[up] = upper_w.get(up, 0) + w
            if liked or coined:
                upper_like[up] = True
        if plays > 0:
            for g in (rec.get("srcs") or []):
                if g and g not in _NON_GENRE_SRC and len(str(g)) >= 2:
                    genre_w[g] = genre_w.get(g, 0) + min(plays, 12)
            d = _to_int((li.get("duration") if li else 0) or rec.get("dur"), 0)
            if 20 <= d <= 1800:
                dur_acc.append(d)
        if li:
            for tg in derive_tags(li):
                if tg == "教程/非曲目":
                    continue
                tag_w[tg] = tag_w.get(tg, 0) + w
                tag_tr[tg] = tag_tr.get(tg, 0) + 1

    # 2) 账号数据（profiles）
    mid = _current_mid()
    account = _taste_account(mid) if include_bili else {"available": False, "reason": "skipped", "note": "include_bili=false"}
    liked_items = []
    for a in (plog.get("act_items") or []):
        if a.get("act") in ("like", "coin", "fav"):
            liked_items.append({"bvid": a.get("bvid"), "title": a.get("title") or "", "upper": a.get("upper") or "",
                                "action": a.get("act"), "ts": a.get("ts") or 0, "from": "play_history"})
            up = a.get("upper") or ""
            if up:
                upper_w[up] = upper_w.get(up, 0) + 2
                upper_like[up] = True
    if account.get("available"):
        for x in (account.get("liked_items") or []):
            liked_items.append({"bvid": x.get("bvid"), "title": x.get("title") or "", "upper": x.get("upper") or "",
                                "action": x.get("action") or "like", "ts": x.get("ts") or 0, "from": "bili_account"})
            up = x.get("upper") or ""
            if up:
                upper_w[up] = upper_w.get(up, 0) + 3
                upper_like[up] = True
        for x in (account.get("history_music") or [])[:10]:
            up = x.get("upper") or ""
            if up and len(up) >= 2:
                upper_w[up] = upper_w.get(up, 0) + 1
    # 去重喜欢曲目（按 bvid，保留先出现的）
    seen_l, liked_uniq = set(), []
    for x in sorted(liked_items, key=lambda z: -int(z.get("ts") or 0)):
        bv = x.get("bvid")
        if bv and bv not in seen_l:
            seen_l.add(bv)
            liked_uniq.append(x)
    liked_uniq = liked_uniq[:12]

    top_tags = [{"name": k, "weight": v, "tracks": tag_tr.get(k, 0)} for k, v in sorted(tag_w.items(), key=lambda x: (-x[1], x[0]))[:top]]
    top_uppers = [{"upper": k, "plays": v, "liked": bool(upper_like.get(k))} for k, v in sorted(upper_w.items(), key=lambda x: (-x[1], x[0]))[:min(8, top)]]
    top_genres = [{"name": k, "plays": v} for k, v in sorted(genre_w.items(), key=lambda x: (-x[1], x[0]))[:min(8, top)]]

    # 3) 常听时段
    hours = plog.get("hours") or {}
    buckets = []
    for label, hs in _HOUR_BUCKETS:
        c = sum(int(hours.get(h, 0) or 0) for h in hs)
        if c > 0:
            buckets.append({"label": label, "count": c})
    buckets.sort(key=lambda x: -x["count"])
    peak_hours = [int(h) for h, c in sorted(hours.items(), key=lambda x: (-int(x[1]), x[0]))[:3] if int(c or 0) > 0]

    # 4) 时长偏好
    avg_dur = int(sum(dur_acc) / len(dur_acc)) if dur_acc else 0
    dur_bucket = ""
    if avg_dur:
        if avg_dur < 90:
            dur_bucket = "1 分钟左右的短曲"
        elif avg_dur < 180:
            dur_bucket = "1-3 分钟"
        elif avg_dur < 300:
            dur_bucket = "3-5 分钟"
        elif avg_dur < 600:
            dur_bucket = "5-10 分钟"
        else:
            dur_bucket = "10 分钟以上长曲/合集"

    # 5) 本地歌单
    lps = read_local_playlists()
    lp_brief = [{"id": p.get("id"), "name": p.get("name"), "count": len(p.get("tracks") or [])} for p in lps[:8]]

    # 6) 喜好搜索关键词（B站搜索用）：tags/genres 补「单曲」后缀，UP 名原样（search_queries 带 kind 供 _bili_queries 使用）
    kws, kw_detail = [], []

    def _add_kw(s, kind):
        s = str(s or "").strip()
        if not s or s in kws:
            return
        kws.append(s)
        kw_detail.append({"q": s, "kind": kind})

    # 标签：先取具体曲风标签（「翻唱」过于宽泛，放最后兜底）；再取听歌主题 genre；再取常听 UP（原样）
    _spec = [t for t in top_tags if t["name"] != "翻唱"]
    _order_tags = (_spec + [t for t in top_tags if t["name"] == "翻唱"])
    for t in _order_tags[:2]:
        kw = TAG_SEARCH_KW.get(t["name"])
        if kw:
            _add_kw(_with_single(" ".join(kw)), "tag")
    for g in top_genres[:2]:
        _add_kw(_with_single(GENRE_QUERY.get(g["name"]) or ""), "genre")
    for u in top_uppers[:2]:
        up = u.get("upper") or ""
        if up and len(up) >= 2:
            _add_kw(up, "upper")
    if len(kw_detail) < 3:
        for t in top_tags:
            if t["name"] == "翻唱" and TAG_SEARCH_KW.get("翻唱"):
                _add_kw("翻唱 单曲", "tag")
                break
    kws = kws[:4]
    kw_detail = kw_detail[:4]

    # 7) 摘要
    parts = []
    if top_tags:
        parts.append("偏好曲风：" + "、".join("%s(%d)" % (t["name"], t["weight"]) for t in top_tags[:5]))
    if top_uppers:
        parts.append("常听 UP：" + "、".join("%s(%d)" % (u["upper"], u["plays"]) for u in top_uppers[:4]))
    if buckets:
        parts.append("常听时段：" + "、".join(b["label"] for b in buckets[:2]))
    if liked_uniq:
        parts.append("喜欢的歌 %d 首（如《%s》）" % (len(liked_uniq), _clip(liked_uniq[0].get("title") or "", 24)))
    if dur_bucket:
        parts.append("时长偏好：" + dur_bucket)
    if lp_brief:
        parts.append("本地歌单：" + "、".join("%s(%d)" % (p["name"], p["count"]) for p in lp_brief[:3]))
    if account.get("available"):
        parts.append("B站账号：历史 %d 条（音乐相关 %d）· 稍后再看 %d · 互动 %d 次" % (
            account.get("history_count") or 0, account.get("history_music_count") or 0,
            account.get("watchlater_count") or 0, account.get("interactions_count") or 0))
    elif account.get("note"):
        notes.append("B 站账号数据不可用：%s" % account.get("note"))
    headline = "；".join(parts) if parts else "本地暂无播放/互动记录，尚未形成画像"

    ph_ok = bool(plog.get("available") and plog.get("total_plays"))
    if ph_ok:
        sources_ok.append("play_history")
    if items:
        sources_ok.append("library")
    if account.get("available"):
        sources_ok.append("bili_account")
    if lps:
        sources_ok.append("local_playlists")
    if not ph_ok:
        notes.append("play_history.db 暂无播放记录（或不可读），播放习惯信号为空")
    if not top_tags and not top_uppers:
        notes.append("曲库/历史中尚未提取到明确的曲风或 UP 偏好")

    return {
        "ok": True, "version": VERSION, "available": bool(sources_ok), "top": top,
        "summary": {
            "headline": headline, "top_tags": top_tags, "top_uppers": top_uppers, "top_genres": top_genres,
            "hours": buckets[:3], "peak_hours": peak_hours, "avg_duration": avg_dur, "duration_bucket": dur_bucket,
            "liked": {"count": len(liked_uniq), "total_actions": sum((plog.get("acts") or {}).values()),
                      "actions": plog.get("acts") or {}, "items": liked_uniq},
            "recent_7d_plays": plog.get("recent_7d") or 0,
            "played_tracks": played_tracks, "total_plays": plog.get("total_plays") or 0,
            "local_playlists": lp_brief,
        },
        "sources": {
            "play_history": {"available": bool(plog.get("available")), "path": _clip(_playlog_path(), 200),
                             "plays": plog.get("total_plays") or 0, "distinct": plog.get("distinct") or 0,
                             "first_ts": plog.get("first_ts") or 0, "last_ts": plog.get("last_ts") or 0,
                             "acts": plog.get("acts") or {}},
            "library": {"available": bool(items), "path": _clip(_library_path(), 200), "total": lib.get("total") or len(items),
                        "played_tracks": played_tracks},
            "bili_account": account,
            "local_playlists": {"available": bool(lps), "path": _clip(_local_playlists_path(), 200),
                                "count": len(lps), "names": [p.get("name") for p in lp_brief]},
        },
        "search_keywords": kws,
        "search_queries": kw_detail,
        "notes": notes[:6],
        "privacy": "只读本机文件（play_history.db / library.json / local_playlists.json / profiles/<mid>/*.json）；不联网、不返回 Cookie 明文",
    }


# ---------------------------------------------------------------- B 站搜索（在线只读）
def _bili_search_videos(queries, pages=1):
    """复用本地 search_online.keyword_playlist_videos（带 180s 缓存）；多关键词并行、失败如实返回 errors。
    返回 {ok, items:[{key,bvid,title,upper,cover,duration,play,cat,music_kind,tag,aid,query,...}], errors, queries, ok_queries}"""
    qs = []
    for q in (queries or []):
        s = _clip(q or "", 80).strip()
        if s and s not in qs:
            qs.append(s)
    qs = qs[:4]
    if not qs:
        return {"ok": False, "error": "no_query", "items": [], "errors": [], "queries": [], "ok_queries": 0}
    try:
        import search_online as so  # type: ignore
    except Exception as e:
        return {"ok": False, "error": "online_search_unavailable: %s" % type(e).__name__, "items": [],
                "errors": ["%s: %s" % (type(e).__name__, str(e)[:80])], "queries": qs, "ok_queries": 0}
    kw_fn = getattr(so, "keyword_playlist_videos", None)
    all_fn = getattr(so, "search_all", None)
    if not callable(kw_fn) and not callable(all_fn):
        return {"ok": False, "error": "online_search_function_missing", "items": [], "errors": [], "queries": qs, "ok_queries": 0}

    def _one(q):
        """单个关键词：串行请求（避免并发触发 B 站 -412 风控）；412/异常时等待 0.8s 重试一次。"""
        last_err = ""
        for attempt in range(2):
            try:
                if callable(kw_fn):
                    r = kw_fn(q, pages)
                    arr = (r or {}).get("items") if isinstance(r, dict) else (r if isinstance(r, list) else [])
                    err = (r or {}).get("error") if isinstance(r, dict) else ""
                else:
                    r = all_fn(q, 1)
                    arr = (r or {}).get("videos") if isinstance(r, dict) else []
                    err = ((r or {}).get("error") or "; ".join((r or {}).get("errors") or [])) if isinstance(r, dict) else ""
                if arr:
                    return q, list(arr or []), ""
                last_err = str(err or "")
                if attempt == 0 and ("412" in last_err or "风控" in last_err or "Precondition" in last_err):
                    time.sleep(0.8)
                    continue
                break
            except Exception as e:
                last_err = "%s: %s" % (type(e).__name__, str(e)[:80])
                break
        return q, [], last_err

    results, errors = [], []
    for _i, q in enumerate(qs):
        q2, arr, err = _one(q)
        results.append((q2, arr))
        if err:
            errors.append("%s: %s" % (_clip(q, 14), str(err)[:60]))
        if _i < len(qs) - 1:
            time.sleep(0.25)
    items, seen, ok_queries = [], set(), 0
    for q, arr in results:
        if arr:
            ok_queries += 1
        for x in arr:
            if not isinstance(x, dict):
                continue
            bv = str(x.get("bvid") or x.get("key") or "").strip()
            if not bv or bv in seen or not re.match(r"^[0-9A-Za-z_#\-\.]{1,40}$", bv):
                continue
            seen.add(bv)
            it = dict(x)
            it["key"], it["bvid"], it["query"] = bv, bv, q
            items.append(it)
    if not items and not ok_queries:
        return {"ok": False, "error": "bili_search_failed", "items": [], "errors": errors[:3], "queries": qs, "ok_queries": 0}
    return {"ok": True, "items": items, "errors": errors[:3], "queries": qs, "ok_queries": ok_queries}


def _online_pseudo(x):
    """search_online 条目 → 与本地曲库同口径的临时曲目（供 derive_tags / _score_item 复用）。"""
    title = _clean_online_title(x.get("title"))
    upper = _clip(x.get("upper") or x.get("author") or "", 60)
    return {
        "key": x.get("key") or x.get("bvid"), "bvid": x.get("bvid") or x.get("key"),
        "aid": _to_int(x.get("aid"), 0), "title": title, "upper": upper,
        "duration": _to_int(x.get("duration"), 0), "cover": x.get("cover") or "",
        "play": _to_int(x.get("play"), 0), "mid": _to_int(x.get("mid"), 0),
        "cat": x.get("cat") or "online", "cat_ext": bool(x.get("cat_ext")), "music_kind": x.get("music_kind") or "",
        "tname": _clip(x.get("tname") or "", 24), "tag": _clip(x.get("tag") or "", 120),
        "folder": "", "desc": "", "online": True, "source": "bili", "adhoc": True, "type": 2, "valid": True,
        "query": x.get("query") or "",
        "_blob": (title + " " + upper + " " + str(x.get("tag") or "")).lower(),
        "_title_l": title.lower(), "_upper_l": upper.lower(), "_desc_l": "",
    }


def _clean_online_title(t):
    s = "" if t is None else str(t)
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("\r", " ").replace("\n", " ").strip()
    return s[:200]


def _score_online_candidates(raw_items, parsed, want_moods, want_tags, want_ai, want_up, hist, lib,
                             taste_ctx=None, strict=True, music_only=True, min_dur=None, max_dur=None,
                             exclude_library=True, listen_gate=False, listen_entry="mood"):
    """在线候选过滤 + 打分（复用 _score_item / derive_tags，口径与本地一致）+ 在线热度/口味加权。
    返回 {"items": [...], "filtered": {reason: count}}"""
    parsed = parsed if isinstance(parsed, dict) else {}
    variants = _artist_variants(parsed.get("artist") or "")
    by_key = lib.get("by_key") or {}
    hist_by = hist.get("by_bvid") or {}
    m0 = MOOD_BY_ID.get(want_moods[0]) if want_moods else None
    min_d = _to_int(min_dur, 0) or (_to_int((m0 or {}).get("min_duration"), 0)) or 30
    max_d = _to_int(max_dur, 0) or (_to_int((m0 or {}).get("max_duration"), 0)) or 1200
    taste_tags = (taste_ctx or {}).get("tags") or set()
    taste_uppers = (taste_ctx or {}).get("uppers") or set()
    out, seen, filtered = [], set(), {}

    def _drop(reason):
        filtered[reason] = filtered.get(reason, 0) + 1

    for x in (raw_items or []):
        if not isinstance(x, dict):
            continue
        bvid = str(x.get("bvid") or x.get("key") or "").strip()
        if not bvid or bvid in seen:
            continue
        if exclude_library and bvid in by_key:
            _drop("in_library")
            continue
        dur = _to_int(x.get("duration"), 0)
        if dur and (dur < min_d or dur > max_d or dur < 15 or dur > 3600):
            _drop("duration")
            continue
        title = _clean_online_title(x.get("title"))
        tl = title.lower()
        if any(h in title or h in tl for h in _ONLINE_REJECT_HINTS):
            _drop("non_music")
            continue
        pseudo = _online_pseudo(x)
        pseudo["title"] = title
        tags_d = derive_tags(pseudo)
        if _is_tutorial(pseudo):
            _drop("non_music")
            continue
        if listen_gate and not _listen_auto_ok(pseudo, entry=listen_entry):
            _drop("listen_gate")
            continue
        cat = pseudo.get("cat") or ""
        if music_only and cat not in ("music", "likely"):
            _drop("non_music")
            continue
        if strict:
            if variants or parsed.get("artist"):
                ok_a, _, _ = _match_artist(pseudo, variants)
                if not ok_a:
                    _drop("artist")
                    continue
            if want_ai is True and "AI翻唱" not in tags_d:
                _drop("ai_cover")
                continue
            if want_ai is False and "AI翻唱" in tags_d:
                _drop("ai_cover")
                continue
            if want_tags and any((not _match_tag(pseudo, tg, tags_d)) for tg in want_tags):
                _drop("tags")
                continue
        rec = hist_by.get(bvid) or {}
        played = _to_int(rec.get("plays"), 0) > 0
        if strict and want_up is True and played:
            _drop("unplayed")
            continue
        if strict and want_up is False and not played:
            _drop("unplayed")
            continue
        score, rs = _score_item(pseudo, tags_d, rec, parsed, want_moods)
        reasons = list(rs or [])
        play = _to_int(x.get("play"), 0)
        if play >= 500000:
            score += 2.0
        elif play >= 100000:
            score += 1.5
        elif play >= 10000:
            score += 1.0
        if play >= 10000:
            reasons.append("B站 %s 万播放" % ("%.1f" % (play / 10000.0)))
        if taste_tags:
            hit_t = [tg for tg in tags_d if tg in taste_tags]
            if hit_t:
                score += 2.0
                reasons.append("合你口味·%s" % hit_t[0])
        up = pseudo.get("upper") or ""
        if up and up in taste_uppers:
            score += 3.0
            reasons.append("你常听的 UP")
        q = x.get("query") or ""
        if q:
            reasons.insert(0, "B站搜索「%s」" % _clip(q, 18))
        reasons = [r for r in dict.fromkeys(reasons) if r]
        item = {
            "key": bvid, "bvid": bvid, "aid": pseudo["aid"], "title": _clip(title, 120), "upper": _clip(up, 40),
            "duration": dur, "duration_text": _dur_text(dur), "cover": pseudo["cover"], "play": play,
            "folder": "", "tname": pseudo["tname"], "tags": tags_d, "is_ai_cover": "AI翻唱" in tags_d,
            "played": played, "play_count": _to_int(rec.get("plays"), 0),
            "last_played": _iso(rec.get("last")) if rec.get("last") else "",
            "genres": [], "score": round(score, 1), "reason": "；".join(reasons[:3]) if reasons else "B站搜索",
            "source": "bili", "online": True, "query": _clip(q, 30),
            "url": "https://www.bilibili.com/video/" + bvid,
        }
        out.append(item)
        seen.add(bvid)
    out.sort(key=lambda z: (-float(z.get("score") or 0), -_to_int(z.get("play"), 0), z["key"]))
    return {"items": out, "filtered": filtered}


def _taste_ctx(t):
    s = (t or {}).get("summary") or {}
    return {
        "tags": set(x.get("name") for x in (s.get("top_tags") or []) if x.get("name")),
        "uppers": set(x.get("upper") for x in (s.get("top_uppers") or []) if x.get("upper")),
        "search_keywords": list((t or {}).get("search_keywords") or []),
        "queries": [x for x in ((t or {}).get("search_queries") or []) if isinstance(x, dict) and x.get("q")],
    }


def _bili_queries(parsed, taste_ctx, want_moods, want_tags, lib=None, max_q=3, variant=None, extra_queries=None):
    """按用户请求 + 口味画像生成 B 站搜索关键词（1~4 个短查询）。
    W64：extra_queries（大模型选的搜索词）优先；variant（来自 nonce 的整数）轮换情绪候选词 → 每次搜的是一批不同的歌。"""
    qs = []

    def add(q):
        s = _clip(str(q or "").strip(), 60)
        if s and s not in qs:
            qs.append(s)

    parsed = parsed if isinstance(parsed, dict) else {}
    for x in (extra_queries or []):
        if len(qs) >= max_q:
            break
        xs = str(x or "").strip()
        add(xs if (" " in xs) else _with_single(xs))
    artist = (parsed.get("artist") or "").strip()
    ai = parsed.get("ai_cover")
    if artist:
        if ai is True:
            add("%s AI翻唱" % artist)
            add("%s 翻唱" % artist)
        elif ai is False:
            add(artist)
            add("%s 翻唱" % artist)
        else:
            add(artist)
    for tg in (want_tags or [])[:2]:
        kw = TAG_SEARCH_KW.get(tg) or tuple(TAG_ALIASES.get(tg, ()))[:2]
        add(_with_single(" ".join(kw) if isinstance(kw, (tuple, list)) else str(tg)))
    if want_moods:
        mid0 = want_moods[0]
        mq = MOOD_SEARCH_Q.get(mid0)
        if mq:
            add(_with_single(mq[0]))
            if len(mq) > 1 and len(qs) < max_q:
                add(_with_single(mq[1]))
        else:
            m = MOOD_BY_ID.get(mid0) or {}
            kws = [k for k in (m.get("keywords") or ()) if k and len(k) >= 2]
            if kws:
                add(_with_single(" ".join(kws[:2])))
                if len(kws) >= 4 and len(qs) < max_q:
                    add(_with_single(" ".join(kws[2:4])))
    if ai is True and not any("AI翻唱" in q or "ai翻唱" in q.lower() for q in qs):
        add((artist + " AI翻唱") if artist else "AI翻唱 单曲")
    if len(qs) < max_q and taste_ctx:
        tq = taste_ctx.get("queries") or []
        if tq:
            for x in tq:
                if len(qs) >= max_q:
                    break
                add(x.get("q") if x.get("kind") == "upper" else _with_single(x.get("q")))
        else:
            for kw in (taste_ctx.get("search_keywords") or []):
                if len(qs) >= max_q:
                    break
                add(_with_single(kw))
    if not qs and lib:
        ups = sorted((lib.get("uppers") or {}).items(), key=lambda x: (-x[1], x[0]))[:2]
        for up, _c in ups:
            add(up)
    if not qs:
        add("高燃 战歌 单曲")
    qs = qs[:max(1, min(4, _to_int(max_q, 3) or 3))]
    if variant is not None and qs and not extra_queries:
        # W64：轮换候选词（同情绪下换一个搜索词 → B 站返回另一批歌，缓存也按词分开）
        pool = []
        if want_moods:
            m = MOOD_BY_ID.get(want_moods[0]) or {}
            kws = [str(k or "").strip() for k in (m.get("keywords") or ()) if len(str(k or "").strip()) >= 2]
            for i in range(len(kws) - 1):
                pool.append(_with_single(kws[i] + " " + kws[i + 1]))
            for g in (m.get("genres") or ()):
                gq = GENRE_QUERY.get(g)
                if gq:
                    pool.append(_with_single(gq))
        if taste_ctx:
            for kw in (taste_ctx.get("search_keywords") or []):
                if kw:
                    pool.append(_with_single(kw))
        pool = [x for x in dict.fromkeys(pool) if x and x not in qs]
        if pool:
            pick = pool[int(variant) % len(pool)]
            qs = list(dict.fromkeys(qs[:-1] + [pick]))
    return qs


def _playlist_name(interp, parsed=None):
    interp = interp if isinstance(interp, dict) else {}
    base = interp.get("mood") or interp.get("artist") or ((interp.get("tags") or [""])[0] if interp.get("tags") else "") or "猜你喜欢"
    return _clip("情绪歌单·%s" % base, 40)


def _vary_order(items, rng=None, excl=None):
    """W64：给候选加随机扰动重排（同分段换序），并把「上一份出现过的 key」排到后面（不够才回填）。"""
    arr = list(items or [])
    if rng is not None and arr:
        scored = []
        for it in arr:
            try:
                sc = float(it.get("score") or 0) + (rng.random() * 2.0)
            except Exception:
                sc = rng.random() * 2.0
            scored.append((sc, it))
        scored.sort(key=lambda z: (-z[0], str(z[1].get("key") or "")))
        arr = [it for _s, it in scored]
    if excl:
        head = [it for it in arr if str(it.get("key") or "") not in excl]
        tail = [it for it in arr if str(it.get("key") or "") in excl]
        arr = head + tail
    return arr


def _w54_enrich_playlist(out, local_playlist, parsed, want_moods, want_tags, want_ai, want_up, lim, lib, hist,
                         use_bili_search=True, taste=True, save_to_library=False, bili_max_queries=3,
                         exclude_favorites=False, rng=None, exclude_keys=None, variant=None, extra_queries=None,
                         listen_gate=True, listen_entry="mood"):
    """W54：在本地歌单结果之上叠加 —— 用户口味画像 + B 站搜索在线候选（按比例融合）+ 写入本地歌单库。
    W64：exclude_favorites=True 时优先只用「不在收藏夹（曲库）里」的 B 站在线结果（搜不到才回退本地）；
         rng / exclude_keys / variant / extra_queries 用于「每次重新生成不一样」（打乱同分段 + 排除上一份 + 轮换搜索词 + 大模型搜索词）。
    返回合并后的歌单列表（同时写回 out 的 count/name/sources/bili_search/taste/saved/summary_text/notes）。"""
    interp = out.get("interpreted") or {}
    local = []
    for it in (local_playlist or []):
        d = dict(it)
        d["source"] = "local"
        d["online"] = False
        if not d.get("reason"):
            d["reason"] = "本地曲库"
        local.append(d)
    lim = max(1, _to_int(lim, DEFAULT_LIMIT) or DEFAULT_LIMIT)
    excl = set()
    for _k in (exclude_keys or []):
        _k = str(_k or "").strip()
        if _k:
            excl.add(_k)

    # ---- 1) 用户喜好画像（只读本地）
    tinfo = {"used": bool(taste), "available": False}
    taste_ctx = None
    if taste:
        try:
            t = get_user_taste(top=8)
            taste_ctx = _taste_ctx(t)
            sm = t.get("summary") or {}
            tinfo = {
                "used": True, "available": bool(t.get("available")),
                "headline": _clip(sm.get("headline") or "", 200),
                "top_tags": [x.get("name") for x in (sm.get("top_tags") or [])][:5],
                "top_uppers": [x.get("upper") for x in (sm.get("top_uppers") or [])][:3],
                "top_genres": [x.get("name") for x in (sm.get("top_genres") or [])][:3],
                "liked_count": int((sm.get("liked") or {}).get("count") or 0),
                "liked_actions": (sm.get("liked") or {}).get("actions") or {},
                "hours": [x.get("label") for x in (sm.get("hours") or [])][:2],
                "duration_bucket": sm.get("duration_bucket") or "",
                "account": {"available": bool((t.get("sources") or {}).get("bili_account", {}).get("available")),
                            "note": _clip((t.get("sources") or {}).get("bili_account", {}).get("note") or "", 120)},
                "search_keywords": taste_ctx.get("search_keywords") or [],
            }
        except Exception as e:
            tinfo = {"used": True, "available": False, "error": type(e).__name__}
            taste_ctx = None
    out["taste"] = tinfo

    # ---- 2) B 站搜索（在线只读）
    binfo = {"requested": bool(use_bili_search), "ok": False, "queries": [], "fetched": 0, "used": 0,
             "filtered": {}, "errors": [], "note": ""}
    online_items = []
    if use_bili_search:
        qs = _bili_queries(parsed, taste_ctx, want_moods, want_tags, lib=lib, max_q=bili_max_queries,
                           variant=variant, extra_queries=extra_queries)
        binfo["queries"] = qs
        raw = _bili_search_videos(qs)
        binfo["fetched"] = len(raw.get("items") or [])
        binfo["ok"] = bool(raw.get("ok"))
        binfo["errors"] = [str(x)[:100] for x in (raw.get("errors") or [])][:3]
        if raw.get("error"):
            binfo["errors"] = ([str(raw.get("error"))[:100]] + binfo["errors"])[:3]
        if raw.get("ok"):
            res = _score_online_candidates(raw.get("items") or [], parsed, want_moods, want_tags, want_ai, want_up,
                                           hist, lib, taste_ctx=taste_ctx, strict=True, music_only=True,
                                           listen_gate=listen_gate, listen_entry=listen_entry)
            online_items = res.get("items") or []
            binfo["filtered"] = res.get("filtered") or {}
            if online_items and (rng is not None or excl):
                online_items = _vary_order(online_items, rng=rng, excl=excl)
        binfo["note"] = ("B站搜索命中 %d 条候选（关键词：%s）" % (len(online_items), "、".join(qs))) if binfo.get("ok") else \
                        ("B站搜索不可用：%s" % ("; ".join(binfo["errors"]) or "网络异常"))
    out["bili_search"] = binfo

    # ---- 3) 融合：排除收藏夹 → 只用 B 站未收藏新歌；否则 在线约 40%（向上取整）+ 本地不足由在线补位 + 在线不足由本地补位
    if online_items and exclude_favorites:
        merged, used_k = [], set()
        for it in online_items:
            k = str(it.get("key") or "")
            if not k or k in used_k:
                continue
            merged.append(it)
            used_k.add(k)
            if len(merged) >= lim:
                break
    elif online_items:
        quota = (lim * ONLINE_RATIO_NUM + ONLINE_RATIO_DEN - 1) // ONLINE_RATIO_DEN
        quota = max(1, quota)
        local_keep = local[:max(0, lim - quota)]
        online_keep = online_items[:max(0, lim - len(local_keep))]
        merged, used_k = [], set()
        for it in list(local_keep) + list(online_keep):
            k = str(it.get("key") or "")
            if not k or k in used_k:
                continue
            merged.append(it)
            used_k.add(k)
        for it in list(online_items) + list(local):
            if len(merged) >= lim:
                break
            k = str(it.get("key") or "")
            if not k or k in used_k:
                continue
            merged.append(it)
            used_k.add(k)
    else:
        merged = local[:lim]

    n_local = sum(1 for x in merged if x.get("source") == "local")
    n_bili = sum(1 for x in merged if x.get("source") == "bili")
    binfo["used"] = n_bili
    name = _playlist_name(interp, parsed)
    out["name"] = name
    out["sources"] = {"local": n_local, "bili": n_bili}
    out["online_count"] = n_bili
    out["summary_text"] = "命中 %d 首（本地 %d · B站搜索 %d；请求最多 %d 首）%s" % (
        len(merged), n_local, n_bili, lim, ("；" + tinfo.get("headline", "")) if tinfo.get("available") and tinfo.get("headline") else "")

    # ---- 4) 说明
    notes = out.setdefault("notes", [])
    if n_bili:
        notes.append("其中 %d 首来自 B 站搜索（关键词：%s）；未入库的在线 BV 可直接播放（前端经既有 /api/audio/<BV> 取流）"
                     % (n_bili, "、".join(binfo.get("queries") or [])))
    if use_bili_search and not binfo.get("ok"):
        notes.append("B 站搜索不可用（%s），已降级为仅本地曲库" % ("; ".join(binfo.get("errors") or []) or "网络异常"))
    elif use_bili_search and binfo.get("ok") and not online_items:
        notes.append("B 站搜索未筛出可用音乐候选（关键词：%s；过滤：%s），本次以本地曲库为主"
                     % ("、".join(binfo.get("queries") or []), json.dumps(binfo.get("filtered") or {}, ensure_ascii=False)))
    if exclude_favorites:
        if n_bili:
            notes.append("已按「排除收藏夹」只用全网搜到的未收藏曲目（本地收藏夹未参与）")
        elif not use_bili_search:
            notes.append("已开启「排除收藏夹」但未开启 B 站搜索 → 已回退本地曲库（收藏夹内）")
        else:
            notes.append("已开启「排除收藏夹」但 B 站搜索没有可用新曲 → 已回退本地曲库（收藏夹内，仍按未听过优先）")
    if tinfo.get("used") and not tinfo.get("available"):
        notes.append("用户画像：本地暂无播放/互动记录，未套用喜好")
    elif tinfo.get("available") and tinfo.get("headline"):
        notes.append("已结合用户喜好：" + _clip(tinfo["headline"], 140))

    # ---- 5) 写入本地歌单库（真实可回看歌单；失败不影响返回）
    tracks = [x for x in (_track_from_item(it) for it in merged) if x]
    saved = {"ok": False, "requested": bool(save_to_library)}
    if merged:
        with _GEN_LOCK:
            _LAST_PLAYLIST.clear()
            _LAST_PLAYLIST.update({"id": "", "name": name, "tracks": tracks, "keys": [t["key"] for t in tracks],
                                   "mood_id": str(interp.get("mood_id") or ""), "ts": time.time()})
            _LAST_GEN_KEYS[:] = [t["key"] for t in tracks]
    if save_to_library and tracks:
        sr = save_playlist_to_library(name=name, tracks=tracks, source="mood")
        saved = dict(sr)
        saved["requested"] = True
        if sr.get("ok"):
            _LAST_PLAYLIST["id"] = sr.get("id") or ""
            notes.append("已保存到本地歌单库：「%s」%d 首（底栏「列表 → 本地歌单」可回看/播放；id=%s）" % (name, len(tracks), sr.get("id") or ""))
        else:
            notes.append("保存到本地歌单库失败：%s" % (sr.get("error") or "unknown"))
    out["saved"] = saved
    out["library_playlist"] = {"id": saved.get("id") or "", "name": name, "count": len(tracks), "saved": bool(saved.get("ok"))}
    return merged


def search_bili(query="", limit=10, min_duration=None, max_duration=None, music_only=True, pages=1):
    """B 站搜索（在线只读）：关键词 → 候选（BV/标题/UP/时长/播放量/封面/是否音乐/是否已在本地曲库）+ 过滤统计。
    网络/风控失败如实返回 ok=false（不编造结果），不写曲库/歌单/账号。"""
    q = _clip(query or "", 80).strip()
    if not q:
        return {"ok": False, "error": "missing_query", "hint": "query 不能为空（如「高燃 战歌」「阿梓 AI翻唱」）", "items": []}
    lim = max(1, min(30, _to_int(limit, 10) or 10))
    raw = _bili_search_videos([q], pages=max(1, min(2, _to_int(pages, 1) or 1)))
    if not raw.get("ok"):
        return {"ok": False, "error": raw.get("error") or "bili_search_failed", "query": q, "online": True, "items": [],
                "errors": raw.get("errors") or [],
                "hint": "B 站搜索暂不可用（网络/风控/Cookie）：可稍后重试，或改用 search_songs 检索本地曲库"}
    lib = _load_library()
    hist = _load_history()
    res = _score_online_candidates(raw.get("items") or [], {"artist": "", "tags": [], "ai_cover": None, "unplayed": None},
                                   [], [], None, None, hist, lib, taste_ctx=None, strict=False,
                                   music_only=(music_only is not False), min_dur=min_duration, max_dur=max_duration,
                                   exclude_library=False)
    lib_keys = set((lib.get("by_key") or {}).keys())
    items = []
    for it in (res.get("items") or [])[:lim]:
        it = dict(it)
        it["in_library"] = it["key"] in lib_keys
        items.append(it)
    return {"ok": True, "query": q, "online": True, "pages": 1, "fetched": len(raw.get("items") or []),
            "count": len(items), "items": items, "filtered": res.get("filtered") or {},
            "errors": raw.get("errors") or [], "total_candidates": len(res.get("items") or []),
            "note": "B 站搜索（在线只读，未写入曲库/歌单/账号）；in_library=true 表示本地曲库已有；播放走既有 /api/audio/<BV>"}


def play_playlist(name="", id="", index=0, append=False, allow_apply=True, wait_s=0.0):
    """把已生成/已保存的歌单切到播放队列（替换并播放 index 首，或 append=True 追加到队尾）。
    name/id 都不传 → 最近一份歌单：内存最近生成的 → 本地歌单库里最近更新的情绪歌单(lp_mood_*/情绪歌单*) → 本地库里第一个。"""
    lists = read_local_playlists()
    pid = _clip(id or "", 60).strip()
    nm = _clip(name or "", 80).strip()
    pick, how = None, ""
    if pid:
        for pl in lists:
            if pl.get("id") == pid:
                pick, how = pl, "id"
                break
    if pick is None and nm:
        cands = [pl for pl in lists if pl.get("name") == nm]
        if not cands:
            cands = [pl for pl in lists if nm and nm in (pl.get("name") or "")]
        if cands:
            cands.sort(key=lambda p: (0 if str(p.get("id") or "").startswith("lp_mood_") else 1, -_to_int(p.get("updatedAt"), 0)))
            pick, how = cands[0], "name"
    if pick is None and not pid and not nm:
        last = dict(_LAST_PLAYLIST or {})
        if last.get("keys"):
            pick, how = {"id": last.get("id") or "", "name": last.get("name") or "情绪歌单",
                         "tracks": [x for x in (_track_from_item(t) for t in (last.get("tracks") or [])) if x]}, "last_generated"
        else:
            moods = [pl for pl in lists if str(pl.get("id") or "").startswith("lp_mood_") or (pl.get("name") or "").startswith("情绪歌单")]
            if moods:
                moods.sort(key=lambda p: -_to_int(p.get("updatedAt"), 0))
                pick, how = moods[0], "latest_mood_in_library"
            elif lists:
                pick, how = lists[0], "latest_in_library"
    if pick is None:
        return {"ok": False, "error": "playlist_not_found",
                "hint": "本地歌单库里没有匹配的歌单（可先用 create_mood_playlist 生成并保存到歌单库）",
                "available": [{"id": p.get("id"), "name": p.get("name"), "count": len(p.get("tracks") or [])} for p in lists[:8]]}
    tracks = [x for x in (_track_from_item(t) for t in (pick.get("tracks") or [])) if x][:MAX_KEYS_APPLY]
    keys = [t["key"] for t in tracks]
    pname = _clip(pick.get("name") or "", 40)
    pinfo = {"id": pick.get("id") or "", "name": pname, "count": len(keys), "matched_by": how, "append": bool(append)}
    if not keys:
        return {"ok": False, "error": "empty_playlist", "playlist": pinfo, "hint": "这个歌单里没有曲目，无法播放"}
    idx = max(0, min(len(keys) - 1, _to_int(index, 0)))
    pinfo["start"] = idx
    if allow_apply is False:
        return {"ok": False, "error": "need_allow_control", "executed": False, "playlist": pinfo,
                "hint": "切换/追加播放队列会改变播放状态：需开启「允许 AI 接管操作」/ 写权限后才执行"}
    r = apply_playlist(keys, name=pname, wait_s=wait_s, tracks=tracks, append=bool(append), start=idx)
    out = {"ok": bool(r.get("ok")), "executed": bool(r.get("executed")), "queued": bool(r.get("queued")),
           "playlist": pinfo, "append": bool(append)}
    for k in ("ui_id", "hint", "error", "status", "frontend_online"):
        if r.get(k) not in (None, ""):
            out[k] = r.get(k)
    ar = r.get("result")
    if isinstance(ar, dict):
        out["result"] = {k: ar.get(k) for k in ("applied", "skipped", "name", "curKey", "title", "missing") if k in ar}
    return out


def _online_candidates(query, limit=5):
    """可选在线候选（不强制）：尝试复用本地 search_online 模块；不可用/无网络时如实返回不可用，不阻塞歌单结果。"""
    q = _clip(query or "", 60)
    if not q:
        return {"ok": False, "error": "empty_query", "items": []}
    try:
        import search_online as so  # type: ignore
    except Exception:
        return {"ok": False, "error": "online_search_unavailable",
                "hint": "本地未找到 search_online 模块或不可导入；未联网搜索", "items": []}
    fn = None
    for nm in ("search", "search_videos", "search_all", "search_bili"):
        f = getattr(so, nm, None)
        if callable(f):
            fn = f
            break
    if fn is None:
        return {"ok": False, "error": "online_search_function_missing", "items": [], "module": getattr(so, "__file__", "")}
    try:
        r = fn(q)
    except Exception as e:
        return {"ok": False, "error": "online_search_failed: %s" % type(e).__name__, "items": []}
    arr = r if isinstance(r, list) else ((r or {}).get("items") or (r or {}).get("results") or []) if isinstance(r, dict) else []
    out = []
    for x in (arr or [])[:max(1, min(10, int(limit)))]:
        if not isinstance(x, dict):
            continue
        out.append({"title": _clip(x.get("title") or "", 90), "bvid": _clip(x.get("bvid") or x.get("key") or "", 24),
                    "upper": _clip(x.get("upper") or x.get("author") or "", 40), "duration": x.get("duration") or 0})
    return {"ok": True, "query": q, "items": out, "note": "在线候选（未入库，不可直接播放；需先收藏/加入曲库）"}


def _score_item(it, tags, rec, parsed, moods):
    score = 0.0
    reasons = []
    plays = int(rec.get("plays") or 0)
    played = plays > 0
    if _is_music(it):
        score += 10
    elif it.get("cat") == "likely":
        score += 6
    else:
        score += 3
    if parsed.get("artist"):
        ok_a, sa, fa = _match_artist(it, _artist_variants(parsed["artist"]))
        if ok_a:
            score += sa * 0.5 + 6
            if fa == "upper":
                reasons.append("UP 主「%s」" % _clip(it.get("upper"), 24))
            elif fa == "title":
                reasons.append("标题含「%s」" % parsed["artist"])
            else:
                reasons.append("简介提到「%s」" % parsed["artist"])
    for tg in parsed.get("tags") or []:
        if _match_tag(it, tg, tags):
            score += 6
            reasons.append("标签：%s" % tg)
    if parsed.get("ai_cover") is True and "AI翻唱" in tags:
        score += 6
        if not any("AI翻唱" in r for r in reasons):
            reasons.append("AI翻唱")
    if parsed.get("unplayed") is True and not played:
        score += 8
        reasons.append("没听过")
    if parsed.get("unplayed") is False and played:
        score += 3 + min(plays, 5)
        reasons.append("听过 %d 次" % plays)
    liked = "like" in (rec.get("acts") or []) or "fav" in (rec.get("acts") or [])
    if liked:
        score += 1.5
    tl = it.get("_title_l") or ""
    dl = it.get("_desc_l") or ""
    tn = (it.get("tname") or "").lower()
    fd = (it.get("folder") or "").lower()
    genres = [str(g) for g in (rec.get("srcs") or [])]
    dur = it.get("duration") or 0
    for mid in moods:
        m = MOOD_BY_ID.get(mid)
        if not m:
            continue
        kw_score = 0.0
        best_kw = ""
        for kw in m["keywords"]:
            k = kw.lower()
            h = 0.0
            if k in tl:
                h = 5.0
            elif k in tn or k in fd:
                h = 3.5
            elif len(k) >= 2 and k in dl:
                h = 2.0
            if h > 0:
                kw_score += h
                if not best_kw:
                    best_kw = kw
        kw_score = min(kw_score, 15.0)
        score += kw_score
        neg = 0.0
        for kw in m["negative"]:
            k = kw.lower()
            if k in tl:
                neg += 8.0
            elif k in tn or k in fd:
                neg += 5.0
            elif len(k) >= 2 and k in dl:
                neg += 3.0
        neg = min(neg, 16.0)
        score -= neg
        if any(g in m["genres"] for g in genres):
            score += 4.0
            if mid == moods[0]:
                best_kw = best_kw or ("常听主题 %s" % genres[0])
        if m.get("min_duration") and dur and dur < m["min_duration"]:
            score -= 3.0
        if m.get("max_duration") and dur and dur > m["max_duration"]:
            score -= 4.0
        if kw_score > 0 and mid == moods[0] and best_kw:
            reasons.insert(0, "氛围·%s（%s）" % (m["label"], best_kw))
        elif neg > 0 and mid == moods[0]:
            reasons.append("含与「%s」相反的元素（降权）" % m["label"])
    if parsed.get("unplayed") is True:
        score -= min(plays, 6) * 1.0
    elif played and not parsed.get("unplayed"):
        score += min(plays, 4) * 0.5
    if dur and dur > 1800:
        score -= 3.0
    reasons = list(dict.fromkeys(reasons))
    return score, reasons


def mood_catalog():
    """W64：给前端情绪歌单设置面板用的情绪/标签表（来自后端 MOOD_PROFILES / TAG_ALIASES，不在前端写死一套）+ 默认设置。"""
    d = {"mood_id": "", "unplayed": True, "exclude_favorites": True, "use_llm": True, "fresh": True}
    try:
        saved = _pref_value("bm_mood_pl_settings_v64")
        if isinstance(saved, str) and saved.strip().startswith("{"):
            try:
                saved = json.loads(saved)
            except Exception:
                saved = None
        if isinstance(saved, dict):
            if isinstance(saved.get("mood_id"), str) and (saved.get("mood_id") == "" or saved.get("mood_id") in MOOD_BY_ID):
                d["mood_id"] = saved.get("mood_id") or ""
            for k in ("unplayed", "exclude_favorites", "use_llm", "fresh"):
                if isinstance(saved.get(k), bool):
                    d[k] = saved.get(k)
    except Exception:
        pass
    return {
        "moods": [{"id": m["id"], "label": m["label"], "energy": m.get("energy") or "",
                   "genres": list(m.get("genres") or ())[:4]} for m in MOOD_PROFILES],
        "tags": list(TAG_ALIASES.keys()),
        "defaults": d,
    }


def _auto_pick_mood(avoid=None, rng=None, now=None):
    """W64：未指定情绪时自动选一个情绪（口味画像 + 时段 + 随机），并避开上次选过的；返回 (mood_id, reason)。
    目的：不再固定从某个情绪（原先前端固定从「高燃炸场」→ 解析成「亢奋」）开始。"""
    avoid = [x for x in (avoid or []) if x in MOOD_BY_ID]
    rng = rng if rng is not None else random.Random()
    hour = time.localtime(now if now is not None else time.time()).tm_hour
    if 0 <= hour <= 5:
        base = {"sleep": 4, "relaxed": 3, "emo": 3, "instrumental": 3, "heal": 2, "focus": 1}
    elif 6 <= hour <= 11:
        base = {"relaxed": 3, "sweet": 3, "focus": 3, "commute": 3, "anime": 3, "guofeng": 2,
                "instrumental": 2, "heal": 2, "nostalgia": 2, "excited": 1, "rock": 1}
    elif 12 <= hour <= 17:
        base = {"relaxed": 3, "focus": 3, "sweet": 2, "commute": 2, "guofeng": 2, "anime": 2, "rock": 2,
                "instrumental": 2, "excited": 2, "heal": 2, "rap": 1, "nostalgia": 2}
    else:
        base = {"excited": 3, "rock": 3, "rap": 2, "emo": 3, "nostalgia": 3, "anime": 2, "heal": 2,
                "sweet": 2, "guofeng": 2, "relaxed": 2}
    w = {}
    for m in MOOD_PROFILES:
        w[m["id"]] = float(base.get(m["id"], 1.0)) + rng.random() * 2.5
    tag_hit = []
    boost = {}
    try:
        t = get_user_taste(top=8)
        sm = (t or {}).get("summary") or {}
        ttags = [str(x.get("name") or "") for x in (sm.get("top_tags") or []) if isinstance(x, dict)]
        tgenres = [str(x.get("name") or "") for x in (sm.get("top_genres") or []) if isinstance(x, dict)]
        for tg in ttags[:8]:
            for mid in _MOODS_FOR_TAG.get(tg, ()):
                if mid in w:
                    boost[mid] = boost.get(mid, 0.0) + 1.2
                    if mid not in tag_hit:
                        tag_hit.append(mid)
        for g in tgenres[:6]:
            for m in MOOD_PROFILES:
                if g and g in (m.get("genres") or ()):
                    boost[m["id"]] = boost.get(m["id"], 0.0) + 0.8
    except Exception:
        pass
    for mid, bv in boost.items():
        if mid in w:
            w[mid] += min(bv, 2.5)   # 口味只做有限加权（封顶），避免某个情绪（如亢奋）永远霸榜
    for mid in avoid:
        if mid in w:
            w[mid] *= 0.05
    ranked = sorted(w.items(), key=lambda kv: (-kv[1], kv[0]))
    top = ranked[:3] or [("relaxed", 1.0)]
    tot = sum(x[1] for x in top) or 1.0
    r = rng.random() * tot
    pick = top[0][0]
    acc = 0.0
    for mid, wt in top:
        acc += wt
        if r <= acc:
            pick = mid
            break
    label = (MOOD_BY_ID.get(pick) or {}).get("label") or pick
    why = "按口味/时段自动选择：%s（%d 点；%s）" % (label, hour, "口味标签加权" if tag_hit else "时段加权")
    return pick, why


def _extract_json_obj(text):
    """从大模型输出里抠出第一个 JSON 对象（容忍 ```json 围栏与前后解释文字）；失败返回 None。"""
    s = str(text or "").strip()
    s = re.sub(r"^```(?:json|JSON)?\s*", "", s)
    s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", s):
        try:
            obj, _end = dec.raw_decode(s[m.start():])
            if isinstance(obj, dict):
                return obj
        except Exception:
            continue
    return None


def _mood_llm_chat(messages, max_tokens=220, temperature=0.85, timeout=None):
    """W64：让大模型参与选歌单 —— 复用 assistant_api / llm_lyric_bridge 既有模型供给（只读选型，不自动拉起本地模型）。
    失败/无可用模型如实返回 ok=False（调用方降级为系统行为标签，并在结果 llm 字段里说明）。"""
    if timeout is None:
        timeout = _MOOD_LLM_TIMEOUT
    if callable(_MOOD_LLM_CALL):
        try:
            r = _MOOD_LLM_CALL(messages, max_tokens=max_tokens, temperature=temperature, timeout=timeout)
            return r if isinstance(r, dict) else {"ok": False, "error": "bad_hook_result"}
        except Exception as e:
            return {"ok": False, "error": "hook_error: %s" % type(e).__name__}
    try:
        import assistant_api as _a  # type: ignore
    except Exception as e:
        return {"ok": False, "error": "assistant_api_unavailable: %s" % type(e).__name__}
    bridge = getattr(_a, "bridge", None)
    fn = getattr(_a, "_call_llm", None)
    if bridge is None or not callable(fn):
        return {"ok": False, "error": "llm_bridge_unavailable"}
    pid = ""
    try:
        for cand in bridge.effective_order():
            st = bridge._profile_status(cand)
            if st.get("available"):
                pid = cand
                break
    except Exception as e:
        return {"ok": False, "error": "provider_probe_failed: %s" % type(e).__name__}
    if not pid:
        return {"ok": False, "error": "no_provider_available"}
    try:
        r = fn(pid, messages, max_tokens=max_tokens, temperature=temperature, timeout=timeout)
    except Exception as e:
        return {"ok": False, "error": "llm_call_error: %s" % type(e).__name__}
    return r if isinstance(r, dict) else {"ok": False, "error": "llm_bad_result"}


def _recent_titles(n=6):
    """最近生成/保存过的情绪歌单名（给大模型做「换一批」参考；只读 local_playlists.json）。"""
    out = []
    try:
        for pl in read_local_playlists():
            nm = str((pl or {}).get("name") or "").strip()
            if nm and pl_is_mood(pl) and nm not in out:
                out.append(nm)
            if len(out) >= n:
                break
    except Exception:
        pass
    return out[:n]


def _llm_select_plan(parsed, want_moods, want_tags, want_up, exclude_favorites=False, auto_mood=False,
                     nonce="", last_titles=None):
    """W64：让大模型从后端情绪表/标签表里选 1 个情绪 + 0~2 个标签 + 2 个 B 站搜索词（只输出 JSON）。
    返回 {"ok": True, "mood_id", "tags", "queries", "reason", "provider", "model", "elapsed_sec"} 或 {"ok": False, "error", ...}。"""
    parsed = parsed if isinstance(parsed, dict) else {}
    moods_txt = "；".join("%s=%s" % (m["id"], m["label"]) for m in MOOD_PROFILES)
    tags_txt = "、".join(TAG_ALIASES.keys())
    try:
        t = get_user_taste(top=8)
        sm = (t or {}).get("summary") or {}
        tt = [str(x.get("name") or "") for x in (sm.get("top_tags") or []) if isinstance(x, dict)][:6]
        tg = [str(x.get("name") or "") for x in (sm.get("top_genres") or []) if isinstance(x, dict)][:5]
        tu = [str(x.get("upper") or "") for x in (sm.get("top_uppers") or []) if isinstance(x, dict)][:3]
        taste_txt = "；".join(x for x in [
            ("常听标签：" + "、".join(tt)) if tt else "",
            ("常听主题：" + "、".join(tg)) if tg else "",
            ("常听UP：" + "、".join(tu)) if tu else "",
            ("口味摘要：" + str(sm.get("headline") or "")[:80]) if sm.get("headline") else "",
        ] if x) or "暂无播放记录"
    except Exception:
        taste_txt = "口味画像读取失败"
    hour = time.localtime().tm_hour
    last_txt = "；".join(_clip(x, 30) for x in (last_titles or [])[:6]) or "无"
    want_txt = []
    if want_moods:
        want_txt.append("用户已指定情绪=%s（必须保留）" % want_moods[0])
    else:
        want_txt.append("用户未指定情绪，请你从情绪表里选一个最合适的")
    if want_tags:
        want_txt.append("用户已指定标签=" + "、".join(want_tags))
    if want_up is True:
        want_txt.append("只要没听过的")
    if exclude_favorites:
        want_txt.append("排除收藏夹（要未收藏的新歌）")
    sys_msg = (
        "你是音乐歌单策划。只能从给定的情绪表里选 1 个情绪 id，可选 0~2 个给定标签，给 2 个适合 B 站搜索的中文关键词（短词，不要引号）。"
        "要结合用户口味与当前时段，并换一批与「最近生成过的」不同的方向。只输出一个 JSON 对象，不要解释："
        '{"mood_id":"...","tags":["..."],"queries":["...","..."],"reason":"一句话理由"}'
    )
    usr_msg = (
        "【情绪表】%s\n【可选标签】%s\n【用户口味】%s\n【当前时段】%d 点\n【要求】%s\n【最近生成过的】%s\n【本次换批种子】%s"
        % (moods_txt, tags_txt, taste_txt, hour, "；".join(want_txt), last_txt, _clip(nonce or "", 24) or "随机")
    )
    messages = [{"role": "system", "content": sys_msg}, {"role": "user", "content": usr_msg}]
    t0 = time.time()
    r = _mood_llm_chat(messages, max_tokens=220, temperature=0.85, timeout=_MOOD_LLM_TIMEOUT)
    elapsed = round(time.time() - t0, 2)
    if not r.get("ok"):
        return {"ok": False, "error": _clip(r.get("error") or "llm_call_failed", 160), "elapsed_sec": elapsed}
    obj = _extract_json_obj(r.get("content") or "")
    if not isinstance(obj, dict):
        return {"ok": False, "error": "llm_bad_json", "elapsed_sec": elapsed}
    mid = str(obj.get("mood_id") or "").strip()
    if mid not in MOOD_BY_ID:
        mid = ""
    tags = []
    raw_tags = obj.get("tags") if isinstance(obj.get("tags"), list) else []
    for tg in raw_tags:
        tg = str(tg or "").strip()
        if tg in TAG_ALIASES and tg not in tags:
            tags.append(tg)
    queries = []
    raw_q = obj.get("queries") if isinstance(obj.get("queries"), list) else []
    for q in raw_q:
        q = _clip(q, 40)
        if q and q not in queries:
            queries.append(q)
    return {"ok": True, "mood_id": mid, "tags": tags[:2], "queries": queries[:2],
            "reason": _clip(obj.get("reason") or "", 140), "provider": r.get("provider") or "",
            "model": r.get("model") or "", "elapsed_sec": elapsed}


def create_mood_playlist(mood="", artist="", tags="", ai_cover=None, unplayed=None, limit=None,
                         apply=False, allow_apply=False, wait_s=0.0, online=False, include_non_music=False,
                         use_bili_search=True, taste=True, save_to_library=False, replace_queue=False,
                         bili_max_queries=3, mood_id="", auto_mood=False, nonce="", exclude_keys=None,
                         fresh=None, exclude_favorites=False, use_llm=None):
    """情绪/场景歌单：原话解析 → 本地曲库检索打分 → W54 叠加 用户口味画像(taste) + B 站搜索在线候选(use_bili_search，默认开，失败降级仅本地)
    按约 4:1 融合 → 列表+理由+来源；save_to_library=True 写入本地歌单库 local_playlists.json；
    apply / replace_queue=True 时经 UI 指令桥替换播放队列并播放首曲（需 allow_apply）。
    W64 新增（都可缺省，旧调用方行为不变）：
      mood_id            手动指定情绪 id（MOOD_BY_ID 之一；空=不指定）
      auto_mood          True 且未指定情绪/原话 → 按口味画像 + 时段 + 随机 自动选一个情绪（不再固定「亢奋」），并避开上次选过的
      use_llm            True=让大模型参与选情绪/标签/搜索词（失败/不可用自动降级为系统行为标签，结果 llm.used 如实标注）；
                         False/None=纯系统：按行为标签（get_user_taste）+ B 站搜索筛选
      exclude_favorites  True=排除收藏夹（曲库=收藏夹）：优先只用 B 站搜到的未收藏曲目，搜不到才回退本地
      nonce / exclude_keys / fresh  「重新生成要不一样」：打乱同分段、轮换搜索词、把上一份的 key 排到后面
    """
    if replace_queue:
        apply = True
    lib = _load_library()
    hist = _load_history()
    items = lib.get("items") or []
    if not items:
        return {"ok": False, "error": "library_unavailable", "hint": "曲库 library.json 不存在或为空（只读）"}
    text = " ".join(str(x) for x in (mood, artist, tags) if x)
    mid_req = str(mood_id or "").strip()
    if mid_req and mid_req not in MOOD_BY_ID:
        mid_req = ""
    auto_mood = bool(auto_mood)
    if not text.strip() and ai_cover is None and unplayed is None and not mid_req and not auto_mood:
        return {"ok": False, "error": "missing_request",
                "hint": "请给出 mood（情绪/场景/原话，如「今天心情很亢奋」「想放松」「古风」「没听过的 AI 翻唱」）或 mood_id / auto_mood / artist / tags / ai_cover / unplayed"}
    parsed = _parse_request(mood, artist=artist, tags=tags, ai_cover=ai_cover, unplayed=unplayed, limit=limit)
    if mid_req:
        # W64：手动指定情绪 id 时直接按该情绪走（不靠标签别名猜；也不会被情绪标签硬过滤拖成 0 首）
        parsed["moods"] = [mid_req]
        parsed["primary_mood"] = mid_req
    variants = _artist_variants(parsed["artist"])
    want_moods = parsed["moods"] or []
    want_tags = parsed["tags"] or []
    want_ai = parsed["ai_cover"]
    want_up = parsed["unplayed"]
    lim = parsed["limit"]

    # ---- W64：每次重新生成不一样（nonce / 排除上一份 / fresh）----
    nonce_s = _clip(nonce or "", 64)
    vary = (fresh is True) or (fresh is None and (bool(nonce_s) or bool(exclude_keys)))
    excl_keys = []
    for k in (exclude_keys if isinstance(exclude_keys, (list, tuple)) else []):
        k = _clip(k, 80)
        if k and k not in excl_keys:
            excl_keys.append(k)
    if vary:
        with _GEN_LOCK:
            for k in list(_LAST_GEN_KEYS):
                if k and k not in excl_keys:
                    excl_keys.append(k)
        excl_keys = excl_keys[:120]
    seed_val = 0
    if nonce_s:
        try:
            seed_val = int(hashlib.md5(nonce_s.encode("utf-8")).hexdigest()[:8], 16)
        except Exception:
            seed_val = sum(ord(ch) for ch in nonce_s)
    rng = random.Random(seed_val if nonce_s else None) if vary else None
    variant = (seed_val if nonce_s else int(time.time() * 1000) % 1000003) if vary else None

    # ---- W64：情绪选择（手动 mood_id > 原话解析 > 自动按口味/时段/随机，避开上次）----
    mood_pick = {"mode": "manual" if mid_req else ("text" if parsed.get("primary_mood") else "auto"),
                 "mood_id": mid_req or parsed.get("primary_mood") or "", "reason": ""}
    if auto_mood and not want_moods:
        avoid = []
        with _GEN_LOCK:
            if _LAST_AUTO_MOOD.get("id"):
                avoid.append(_LAST_AUTO_MOOD["id"])
        last_mid = str(dict(_LAST_PLAYLIST or {}).get("mood_id") or "")
        if last_mid and last_mid not in avoid:
            avoid.append(last_mid)
        picked, why = _auto_pick_mood(avoid=avoid, rng=rng)
        if picked:
            want_moods = [picked]
            parsed["moods"] = [picked]
            parsed["primary_mood"] = picked
            mood_pick = {"mode": "auto", "mood_id": picked, "reason": why}
            with _GEN_LOCK:
                _LAST_AUTO_MOOD["id"] = picked

    # ---- W64：大模型参与选择（开：大模型选情绪/标签/搜索词；关：纯系统行为标签 + B 站搜索）----
    llm_info = {"requested": bool(use_llm), "used": False, "mode": ("llm" if use_llm else "system_behavior")}
    llm_tags = []
    llm_queries = []
    if use_llm:
        try:
            plan = _llm_select_plan(parsed, want_moods, want_tags, want_up, exclude_favorites=bool(exclude_favorites),
                                    auto_mood=bool(auto_mood and not mid_req), nonce=nonce_s,
                                    last_titles=_recent_titles())
        except Exception as e:
            plan = {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:80])}
        plan = plan if isinstance(plan, dict) else {"ok": False, "error": "llm_bad_plan"}
        for k in ("provider", "model", "reason", "elapsed_sec", "error"):
            if plan.get(k) not in (None, ""):
                llm_info[k] = plan.get(k)
        if plan.get("ok"):
            llm_info["used"] = True
            lmid = str(plan.get("mood_id") or "")
            if lmid in MOOD_BY_ID and (not want_moods or (auto_mood and not mid_req)):
                want_moods = [lmid]
                parsed["moods"] = [lmid]
                parsed["primary_mood"] = lmid
                mood_pick = {"mode": "llm", "mood_id": lmid, "reason": _clip(plan.get("reason") or "", 120)}
                with _GEN_LOCK:
                    _LAST_AUTO_MOOD["id"] = lmid
            for tg in (plan.get("tags") or []):
                tg = str(tg or "").strip()
                if tg in TAG_ALIASES and tg not in llm_tags and tg not in want_tags:
                    llm_tags.append(tg)
            for q in (plan.get("queries") or []):
                q = _clip(q, 40)
                if q and q not in llm_queries:
                    llm_queries.append(q)
            llm_tags = llm_tags[:2]
            llm_queries = llm_queries[:2]
        else:
            llm_info["used"] = False
            llm_info["fallback"] = "system_behavior"
            if not llm_info.get("error"):
                llm_info["error"] = "llm_unavailable"
        llm_info["mood_id"] = str(parsed.get("primary_mood") or "")
        llm_info["tags"] = list(llm_tags)
        llm_info["queries"] = list(llm_queries)
    # 大模型给的标签只做加权（不硬过滤，避免把结果拖成 0 首）；用户显式指定的 tags 仍按原逻辑硬过滤
    scoring_parsed = dict(parsed)
    scoring_parsed["tags"] = list(dict.fromkeys(list(want_tags) + list(llm_tags)))

    funnel = {"library": len(items)}
    cands = []
    stage_counts = {}
    for it in items:
        if not it.get("key"):
            continue
        if (not include_non_music) and (it.get("cat") == "invalid" or _is_tutorial(it)):
            continue
        if (not include_non_music) and not _listen_auto_ok(it, entry="mood"):
            continue
        tags_d = derive_tags(it)
        rec = _history_for(it, hist)
        if variants:
            ok_a, _, _ = _match_artist(it, variants)
            if not ok_a:
                continue
            stage_counts["artist"] = stage_counts.get("artist", 0) + 1
        if want_ai is True and "AI翻唱" not in tags_d:
            continue
        if want_ai is False and "AI翻唱" in tags_d:
            continue
        if want_ai is not None:
            stage_counts["ai_cover"] = stage_counts.get("ai_cover", 0) + 1
        if want_tags and any((not _match_tag(it, tg, tags_d)) for tg in want_tags):
            continue
        if want_tags:
            stage_counts["tags"] = stage_counts.get("tags", 0) + 1
        played = int(rec.get("plays") or 0) > 0
        if want_up is True and played:
            continue
        if want_up is False and not played:
            continue
        if want_up is not None:
            stage_counts["unplayed"] = stage_counts.get("unplayed", 0) + 1
        if want_moods or (not variants and not want_tags and want_ai is None and want_up is None):
            if not _is_music(it) and not variants and not want_tags:
                continue
        score, reasons = _score_item(it, tags_d, rec, scoring_parsed, want_moods)
        if want_tags or variants or want_ai is not None or want_up is not None:
            if score <= 0:
                continue
        elif want_moods and score <= 8:
            # 仅氛围时：过滤掉明显不沾边的
            continue
        cands.append((score, it, tags_d, rec, reasons))
    funnel.update(stage_counts)
    if rng is not None and cands:
        # W64：同分段加随机扰动（分数不变，只改排序）→ 每次换一批顺序/边界候选
        jit = {}
        for c in cands:
            jit[c[1]["key"]] = rng.random() * 2.0
        cands.sort(key=lambda x: (-(x[0] + jit.get(x[1]["key"], 0.0)), int(x[3].get("plays") or 0), x[1]["key"]))
    else:
        cands.sort(key=lambda x: (-x[0], int(x[3].get("plays") or 0), x[1]["key"]))
    if excl_keys:
        # W64：上一份出现过的曲目排到后面（不够才回填）
        ex = set(excl_keys)
        cands = [c for c in cands if c[1]["key"] not in ex] + [c for c in cands if c[1]["key"] in ex]
    playlist = []
    for score, it, tags_d, rec, reasons in cands[:lim]:
        plays = int(rec.get("plays") or 0)
        rs = list(reasons)
        if not rs:
            if want_moods:
                rs.append("氛围·%s" % MOOD_BY_ID[want_moods[0]]["label"])
            else:
                rs.append("曲库推荐")
        playlist.append({
            "key": it["key"], "title": _clip(it.get("title"), 120), "upper": _clip(it.get("upper"), 40),
            "duration": it.get("duration") or 0, "duration_text": _dur_text(it.get("duration") or 0),
            "folder": it.get("folder") or "", "tname": it.get("tname") or "",
            "tags": tags_d, "is_ai_cover": "AI翻唱" in tags_d,
            "played": plays > 0, "play_count": plays,
            "last_played": _iso(rec.get("last")) if rec.get("last") else "",
            "genres": list(rec.get("srcs") or []),
            "score": round(score, 1), "reason": "；".join(rs[:3]),
        })
    if parsed.get("primary_mood"):
        mp = MOOD_BY_ID[parsed["primary_mood"]]
        interp = {"mood": mp["label"], "mood_id": mp["id"], "energy": mp.get("energy"),
                  "keywords": list(mp["keywords"])[:8], "visual_hint": mp.get("visual_hint")}
    else:
        interp = {"mood": "", "mood_id": "", "energy": "", "keywords": [], "visual_hint": ""}
    interp.update({"artist": parsed["artist"], "artist_source": parsed["artist_src"], "tags": want_tags,
                   "ai_cover": want_ai, "unplayed": want_up, "limit": lim, "source_text": parsed["text"],
                   "mood_pick": mood_pick, "mood_auto": bool(mood_pick.get("mode") in ("auto", "llm"))})
    out = {
        "ok": True, "version": VERSION, "applied": False, "apply_result": None,
        "interpreted": interp, "count": len(playlist), "requested": lim,
        "total_candidates": len(cands), "funnel": funnel, "playlist": playlist,
        "online_candidates": None, "suggestion": None, "notes": [],
        "name": _playlist_name(interp), "sources": {"local": len(playlist), "bili": 0},
        "summary_text": "", "bili_search": None, "taste": None, "saved": {"ok": False, "requested": False},
        "library_playlist": {"id": "", "name": _playlist_name(interp), "count": 0, "saved": False},
        "llm": llm_info,
        "generation": {"nonce": nonce_s, "fresh": bool(vary), "excluded_last": len(excl_keys),
                       "exclude_favorites": bool(exclude_favorites), "auto_mood": bool(auto_mood),
                       "mood_pick": mood_pick, "variant": variant, "llm_tags": list(llm_tags),
                       "llm_queries": list(llm_queries)},
    }
    # W54：叠加用户口味画像 + B 站搜索在线候选 + 写入本地歌单库（失败自动降级，不影响已生成结果）
    playlist = _w54_enrich_playlist(out, playlist, scoring_parsed, want_moods, want_tags, want_ai, want_up, lim, lib, hist,
                                    use_bili_search=use_bili_search, taste=taste,
                                    save_to_library=save_to_library, bili_max_queries=bili_max_queries,
                                    exclude_favorites=bool(exclude_favorites), rng=rng, exclude_keys=excl_keys,
                                    variant=variant, extra_queries=(llm_queries or None),
                                    listen_gate=(not include_non_music), listen_entry="mood")
    out["playlist"] = playlist
    out["count"] = len(playlist)
    # 为空时的解释 / 放宽建议 / 在线候选
    if not playlist:
        notes = []
        a = parsed["artist"]
        if a:
            # 该歌手本地是否存在（只按 artist 统计）
            cnt_artist = 0
            for it in items:
                ok_a, _, _ = _match_artist(it, variants)
                if ok_a and not _is_tutorial(it) and it.get("cat") != "invalid":
                    cnt_artist += 1
            if cnt_artist == 0:
                notes.append("本地曲库（%d 首）里没有找到与「%s」相关的曲目" % (len(items), a))
                if online:
                    oc = _online_candidates(a, 5)
                    out["online_candidates"] = oc
                    if oc.get("ok"):
                        notes.append("已给出在线候选 %d 条（未入库，不能直接播放）" % len(oc.get("items") or []))
                    else:
                        notes.append("在线候选不可用：%s" % oc.get("error"))
                else:
                    notes.append("未开启在线搜索（online=false）；可把 online 设为 true 或先收藏相关歌曲到曲库")
            else:
                notes.append("本地有「%s」相关曲目 %d 首，但同时满足当前全部条件（%s）的为 0 首"
                             % (a, cnt_artist, "、".join([x for x in [
                                 ("只要 AI 翻唱" if want_ai is True else ("排除 AI 翻唱" if want_ai is False else "")),
                                 ("只要没听过的" if want_up is True else ("只要听过的" if want_up is False else "")),
                                 ("标签 " + "/".join(want_tags) if want_tags else ""),
                                 ("氛围 " + MOOD_BY_ID[want_moods[0]]["label"] if want_moods else ""),
                             ] if x]) or "氛围"))
        else:
            notes.append("没有同时满足全部条件的曲目（本地曲库 %d 首）" % len(items))
        # 放宽建议：逐项去掉约束统计
        relax = []
        base_ok, _sa, _fa = True, 0, ""
        for it in items:
            if _is_tutorial(it) or it.get("cat") == "invalid":
                continue
            td = derive_tags(it)
            rec = _history_for(it, hist)
            if variants:
                ok_a, _, _ = _match_artist(it, variants)
                if not ok_a:
                    continue
            if want_ai is True and "AI翻唱" not in td:
                continue
            if want_ai is False and "AI翻唱" in td:
                continue
            if want_tags and any((not _match_tag(it, tg, td)) for tg in want_tags):
                continue
            if want_moods and MOOD_BY_ID.get(want_moods[0]):
                m = MOOD_BY_ID[want_moods[0]]
                s, _r = _score_item(it, td, rec, {"artist": parsed["artist"], "tags": want_tags}, want_moods)
                if s <= 8:
                    continue
            relax.append((it, rec))
        if relax:
            sample = [{"key": x[0]["key"], "title": _clip(x[0]["title"], 60), "upper": _clip(x[0]["upper"], 24),
                       "played": int(x[1].get("plays") or 0) > 0, "ai_cover": "AI翻唱" in derive_tags(x[0])}
                      for x in relax[:5]]
            out["suggestion"] = {
                "relax": ("去掉「没听过的」限制后" if want_up is True else "放宽条件后"),
                "count": len(relax), "sample": sample,
                "hint": "可去掉 unplayed/ai_cover 限制之一重试，或用 search_songs 查看全部候选",
            }
            notes.append("放宽「%s」可得 %d 首（示例：%s）" % (out["suggestion"]["relax"], len(relax), sample[0]["title"] if sample else ""))
        out["notes"] = notes
        if online and parsed["artist"] and out["online_candidates"] is None:
            oc = _online_candidates(parsed["artist"], 5)
            out["online_candidates"] = oc
    else:
        if want_up is True:
            out["notes"].append("已按「没听过的」过滤（play_history.db 中无播放记录）")
        if want_ai is True:
            out["notes"].append("已按 AI 翻唱过滤（标题/简介/分区派生：AI翻唱）")
        if parsed["artist"]:
            out["notes"].append("歌手/关键词「%s」（来源：%s）命中本地曲库" % (parsed["artist"], parsed["artist_src"]))
    # W64：把「情绪怎么选的 / 大模型有没有参与 / 本次换批」写进说明（前端 toast 也读 llm）
    try:
        if use_llm:
            if llm_info.get("used"):
                out["notes"].append("大模型参与选择：情绪=%s%s（%s）" % (
                    (MOOD_BY_ID.get((want_moods or [""])[0]) or {}).get("label") or "未变",
                    ("；标签=" + "/".join(llm_tags)) if llm_tags else "",
                    llm_info.get("model") or llm_info.get("provider") or "llm"))
            else:
                out["notes"].append("大模型未参与（%s），已按系统行为标签 + B 站搜索筛选" % (llm_info.get("error") or "不可用"))
        if auto_mood and mood_pick.get("mode") == "auto" and mood_pick.get("reason"):
            out["notes"].append(mood_pick.get("reason"))
    except Exception:
        pass
    # 应用（替换播放队列并播放首曲）——仅当显式 apply 且允许接管
    if apply:
        if not allow_apply:
            out["apply_result"] = {"ok": False, "error": "need_allow_control", "executed": False,
                                   "hint": "歌单已生成，但应用队列会改变播放状态：需开启「允许 AI 接管操作」/ 写权限后才执行"}
        elif not playlist:
            out["apply_result"] = {"ok": False, "error": "empty_playlist", "executed": False}
        else:
            keys = [x["key"] for x in playlist][:MAX_KEYS_APPLY]
            tracks = [x for x in (_track_from_item(x) for x in playlist) if x][:MAX_KEYS_APPLY]
            name = out.get("name") or _clip("情绪歌单·%s" % (interp.get("mood") or interp.get("artist") or "推荐"), 40)
            r = apply_playlist(keys, name=name, wait_s=wait_s, tracks=tracks)
            out["apply_result"] = r
            out["applied"] = bool(r.get("ok"))
    return out


def apply_playlist(keys, name="", wait_s=0.0, tracks=None, append=False, start=0):
    """经 UI 指令桥入队 playlist_apply：W54 可带 tracks（未入库在线 BV 先由前端注册进 byKey）+ append/start。
    前端 doPlaylistApply：replaceQueuePlay(keys, null, start) 替换队列并从 start 首播放；append=True 追加到队尾。"""
    ks = []
    for k in (keys or [])[:MAX_KEYS_APPLY]:
        s = _clip(k or "", 80)
        if s and s not in ks:
            ks.append(s)
    trs = [x for x in (_track_from_item(t) for t in (tracks or []) if isinstance(t, dict)) if x][:MAX_KEYS_APPLY]
    if not ks:
        ks = [t["key"] for t in trs]
    if not ks:
        return {"ok": False, "error": "missing_keys", "executed": False}
    payload = {"keys": ks, "name": _clip(name or "", 40)}
    if trs:
        by = {t["key"]: t for t in trs}
        seq = [by[k] for k in ks if k in by]
        if seq:
            payload["tracks"] = seq[:MAX_KEYS_APPLY]
    if append:
        payload["append"] = True
    try:
        st = int(start or 0)
    except Exception:
        st = 0
    if st > 0:
        payload["start"] = max(0, min(MAX_KEYS_APPLY - 1, st))
    return dispatch_ui("playlist_apply", payload, wait_s)


# ===========================================================================
# 6. 审美预设（模糊感受 → 具体视觉设置组合）
# ===========================================================================
def _c(action, **args):
    return {"action": action, "args": args}


VISUAL_MOOD_PRESETS = (
    {
        "id": "kaleido_black", "label": "五彩斑斓的黑", "english": "kaleidoscopic black",
        "aliases": ("五彩斑斓的黑", "五彩斑斓", "彩色黑", "霓虹黑", "赛博黑", "极夜霓虹", "炫彩黑", "斑斓", "bling黑"),
        "keywords": ("五彩斑斓", "霓虹", "炫彩", "斑斓", "彩虹", "炫酷", "酷炫", "花哨", "绚"),
        "description": "深黑底 + 高饱和多色流转：星夜深色主题 + 全屏特效底 + 自动色调随歌变色 + 霓虹圆环/万花筒流光电音阶 + 歌词霓虹辉光与情绪色填充 + 左右错开大字号",
        "commands": [
            _c("ui_set_theme", theme="nebula", lum="dark"),
            _c("ui_set_appearance", key="fx_bg_mode", value="solid"),
            _c("ui_set_appearance", key="bg_mode", value="fx"),
            _c("ui_set_appearance", key="auto_hue", value=True),
            _c("ui_set_appearance", key="fx_cover_mode", value="pulse"),
            _c("ui_set_appearance", key="lyric_fill_mode", value="theme"),
            _c("ui_set_appearance", key="lyric_anim", value="blur"),
            _c("ui_set_appearance", key="motion", value="on"),
            _c("stage_set_layout", preset="stagger_lr"),
            _c("stage_auto_set", intensity=2),
            _c("effect_set", name="beat_shake", **{"on": True, "value": 0.35, "scene": "fs"}),
            _c("effect_set", name="beat_auto", **{"on": True, "value": 0.55}),
            _c("effect_set", name="ring", value="ncs_neon"),
            _c("effect_set", name="bgfx", **{"on": True, "value": "gpt_iris_fluid", "alpha": 72}),
            _c("effect_set", name="danmaku", **{"on": True}),
            _c("lyric_style_set", layout="fill", **{"switch": "glow", "font_scale": 1.2}),
        ],
        "summary": ("深黑底色：主题=星夜 + 暗色 + 全屏背景=solid(纯色黑底)", "多色流转：自动色调背景=开 + 舞台律动=gpt_iris_fluid(虹彩流体) α72 + 外圈=ncs_neon(霓虹圆环)", "律动强度：beat_shake 0.35(全屏) + beat_auto 0.55 + 自动强度 2", "歌词：巨幕版式 + 霓虹辉光(glow) + 情绪色反色填充 + 字号 1.2x + 切句模糊动效", "舞台：左右错开·对称分岔（霓虹环） + 动效档=on + 弹幕=开"),
    },
    {
        "id": "cyberpunk", "label": "赛博朋克/霓虹夜城",
        "aliases": ("赛博朋克", "赛博", "霓虹夜城", "夜之城", "故障风", "未来感", "电子夜", "cyberpunk"),
        "keywords": ("赛博", "未来", "科技", "霓虹", "故障", "夜城", "机甲"),
        "description": "紫青霓虹 + 高反差暗色 + 霓虹环与棱镜律动 + 冷色歌词辉光",
        "commands": [
            _c("ui_set_theme", theme="nebula", lum="dark"),
            _c("ui_set_appearance", key="fx_bg_mode", value="solid"),
            _c("ui_set_appearance", key="auto_hue", value=True),
            _c("ui_set_appearance", key="fx_cover_mode", value="pulse"),
            _c("ui_set_appearance", key="lyric_fill_mode", value="theme"),
            _c("ui_set_appearance", key="motion", value="on"),
            _c("stage_set_layout", preset="stagger_lr"),
            _c("stage_auto_set", intensity=2),
            _c("effect_set", name="ring", value="ncs_neon"),
            _c("effect_set", name="bgfx", **{"on": True, "value": "ncs_prism", "alpha": 65}),
            _c("lyric_style_set", layout="lr", **{"switch": "glow", "font_scale": 1.1}),
        ],
        "summary": ("主题=星夜/暗；全屏背景=solid；自动色调=开", "外圈=ncs_neon 霓虹圆环；舞台背景律动=ncs_prism(棱镜) α65", "舞台=左右错开·对称分岔 + 自动强度 2", "歌词=左右双栏 + 霓虹辉光 + 情绪色填充"),
    },
    {
        "id": "hype", "label": "高燃/炸场",
        "aliases": ("高燃", "炸场", "燃", "亢奋", "嗨起来", "炸裂", "舞台感", "演唱会", "热血", "打鸡血", "亢", "hyper", "hype"),
        "keywords": ("高燃", "燃", "炸", "热血", "劲爆", "炸场", "摇滚"),
        "description": "K 歌主场大字 + 最强律动（抖动/自动拍/爆裂外圈/舞台流光）+ 暖金绯红高能配色",
        "commands": [
            _c("ui_set_theme", theme="crimson", lum="dark"),
            _c("ui_set_appearance", key="auto_hue", value=True),
            _c("ui_set_appearance", key="fx_bg_mode", value="mvblur"),
            _c("ui_set_appearance", key="motion", value="on"),
            _c("stage_set_layout", preset="ktv_stage"),
            _c("stage_auto_set", intensity=2),
            _c("effect_set", name="beat_shake", **{"on": True, "value": 0.6, "scene": "fs"}),
            _c("effect_set", name="beat_auto", **{"on": True, "value": 0.8}),
            _c("effect_set", name="ring", value="orbit_burst"),
            _c("effect_set", name="bgfx", **{"on": True, "value": "v2_beams", "alpha": 80}),
            _c("lyric_style_set", layout="fill", **{"switch": "pop", "font_scale": 1.3}),
        ],
        "summary": ("主题=绯红/暗；全屏背景=mvblur；自动色调=开", "舞台=K歌主场·大字外置封面 + 自动强度 2", "律动拉满：beat_shake 0.6(全屏) + beat_auto 0.8 + 外圈=orbit_burst(星环粒子) + 后台流光=v2_beams α80", "歌词=巨幕 + 弹跳(pop)特效 + 字号 1.3x"),
    },
    {
        "id": "soft_heal", "label": "温柔/治愈",
        "aliases": ("温柔", "治愈", "温暖", "柔和", "软", "安静放松", "暖心", "抚慰", "舒缓"),
        "keywords": ("温柔", "治愈", "暖", "柔和", "舒缓", "轻"),
        "description": "暖金浅色或樱粉 + 极简分置 + 弱律动 + 淡入歌词，画面干净不刺眼",
        "commands": [
            _c("ui_set_theme", theme="ember", lum="dark"),
            _c("ui_set_appearance", key="auto_hue", value=True),
            _c("ui_set_appearance", key="bg_mode", value="default"),
            _c("ui_set_appearance", key="bg_blur", value=24),
            _c("ui_set_appearance", key="motion", value="auto"),
            _c("stage_set_layout", preset="minimal_side"),
            _c("stage_auto_set", intensity=1),
            _c("effect_set", name="beat_shake", **{"on": False}),
            _c("effect_set", name="beat_auto", **{"on": False, "value": 0.2}),
            _c("effect_set", name="ring", value="audio_smooth"),
            _c("effect_set", name="bgfx", **{"on": True, "value": "wmp_aurora", "alpha": 45}),
            _c("lyric_style_set", **{"switch": "fade", "font_scale": 1.0}),
        ],
        "summary": ("主题=暖金/暗；自动色调=开；网页背景=default + 毛玻璃模糊 24", "舞台=极简分置·左封面右歌词 + 自动强度 1", "弱律动：beat_shake 关；外圈=audio_smooth(极光声波) + 背景律动=wmp_aurora(极光) α45", "歌词切句=淡入(fade) + 字号 1.0x"),
    },
    {
        "id": "guofeng_ink", "label": "古风/水墨",
        "aliases": ("古风", "国风", "水墨", "仙侠", "江湖", "中国风", "汉服", "戏腔", "古韵"),
        "keywords": ("古风", "国风", "水墨", "仙侠", "江湖", "古韵", "戏腔"),
        "description": "暖金暗调 + 方正大字舞台 + 柔和环 + 淡入/扫色歌词，克制留白",
        "commands": [
            _c("ui_set_theme", theme="ember", lum="dark"),
            _c("ui_set_appearance", key="auto_hue", value=False),
            _c("ui_set_appearance", key="fx_bg_mode", value="mvblur"),
            _c("ui_set_appearance", key="bg_blur", value=16),
            _c("ui_set_appearance", key="lyric_fill_mode", value="accent"),
            _c("ui_set_appearance", key="motion", value="auto"),
            _c("stage_set_layout", preset="ktv_stage"),
            _c("stage_auto_set", intensity=1),
            _c("effect_set", name="beat_shake", **{"on": True, "value": 0.2, "scene": "fs"}),
            _c("effect_set", name="ring", value="audio_smooth"),
            _c("effect_set", name="bgfx", **{"on": True, "value": "v2_smoke", "alpha": 50}),
            _c("lyric_style_set", layout="mv", **{"switch": "sweep", "font_scale": 1.15}),
        ],
        "summary": ("主题=暖金/暗；全屏背景=mvblur + 毛玻璃模糊 16", "舞台=K歌主场大字 + 自动强度 1", "律动克制：beat_shake 0.2 + 外圈=audio_smooth + 背景=v2_smoke(烟雾丝线) α50", "歌词=KTV MV 双行 + 扫色(sweep) + 字号 1.15x"),
    },
    {
        "id": "midnight_emo", "label": "深夜 emo",
        "aliases": ("深夜", "emo", "emo了", "孤独", "伤感", "难过", "失眠", "午夜", "致郁", "心碎", "丧"),
        "keywords": ("深夜", "emo", "伤感", "孤独", "难过", "失眠", "丧"),
        "description": "星夜深色 + 极简分置 + 近关闭律动 + 慢淡入歌词 + 低亮度蓝紫氛围",
        "commands": [
            _c("ui_set_theme", theme="ocean", lum="dark"),
            _c("ui_set_appearance", key="auto_hue", value=False),
            _c("ui_set_appearance", key="fx_bg_mode", value="mvblur"),
            _c("ui_set_appearance", key="bg_blur", value=36),
            _c("ui_set_appearance", key="lyric_fill_mode", value="theme"),
            _c("ui_set_appearance", key="motion", value="reduced"),
            _c("stage_set_layout", preset="minimal_side"),
            _c("stage_auto_set", intensity=0),
            _c("effect_set", name="beat_shake", **{"on": False}),
            _c("effect_set", name="beat_auto", **{"on": False, "value": 0.15}),
            _c("effect_set", name="ring", value="audio_smooth"),
            _c("effect_set", name="bgfx", **{"on": True, "value": "v2_ridge", "alpha": 35}),
            _c("lyric_style_set", layout="mv", **{"switch": "fade", "font_scale": 0.95}),
        ],
        "summary": ("主题=海盐/暗；全屏背景=mvblur + 毛玻璃模糊 36", "舞台=极简分置 + 自动强度 0（收敛）；动效档=reduced", "律动近关：beat_shake 关 + 背景=v2_ridge α35 + 外圈=audio_smooth", "歌词=MV双行 + 淡入 + 字号 0.95x"),
    },
    {
        "id": "minimal_focus", "label": "极简/专注",
        "aliases": ("极简", "专注", "安静", "学习", "工作", "干净", "克制", "素", "办公", "专注模式", "minimal"),
        "keywords": ("极简", "专注", "安静", "学习", "工作", "干净", "克制", "素"),
        "description": "海盐冷色 + MV 克制字 + 关抖动/关环绕 + 弱背景，去掉干扰",
        "commands": [
            _c("ui_set_theme", theme="ocean", lum="dark"),
            _c("ui_set_appearance", key="auto_hue", value=False),
            _c("ui_set_appearance", key="bg_mode", value="default"),
            _c("ui_set_appearance", key="bg_blur", value=12),
            _c("ui_set_appearance", key="motion", value="reduced"),
            _c("stage_set_layout", preset="mv_clean"),
            _c("stage_auto_set", intensity=0),
            _c("effect_set", name="beat_shake", **{"on": False}),
            _c("effect_set", name="beat_auto", **{"on": False, "value": 0.1}),
            _c("effect_set", name="ring", value="off"),
            _c("effect_set", name="bgfx", **{"on": False}),
            _c("effect_set", name="danmaku", **{"on": False}),
            _c("lyric_style_set", layout="mv", **{"switch": "none", "font_scale": 0.95}),
        ],
        "summary": ("主题=海盐/暗；网页背景=default + 毛玻璃模糊 12；动效档=reduced", "舞台=MV本位·克制字 + 自动强度 0", "关闭干扰：beat_shake 关 + 外圈 off + 背景律动 关 + 弹幕 关", "歌词=MV双行 + 无特效(none) + 字号 0.95x"),
    },
    {
        "id": "sweet_pink", "label": "甜/少女心",
        "aliases": ("粉", "粉嫩", "少女心", "甜", "可爱", "萌", "恋爱", "心动", "sweet", "糖果"),
        "keywords": ("粉", "甜", "可爱", "少女", "萌", "恋爱", "心动"),
        "description": "樱粉暗色 + 脉冲封面 + 粉嫩光环 + 弹跳歌词",
        "commands": [
            _c("ui_set_theme", theme="sakura", lum="dark"),
            _c("ui_set_appearance", key="auto_hue", value=True),
            _c("ui_set_appearance", key="fx_cover_mode", value="pulse"),
            _c("ui_set_appearance", key="lyric_fill_mode", value="accent"),
            _c("ui_set_appearance", key="motion", value="auto"),
            _c("stage_set_layout", preset="gmv_badge"),
            _c("stage_auto_set", intensity=1),
            _c("effect_set", name="beat_shake", **{"on": True, "value": 0.25, "scene": "fs"}),
            _c("effect_set", name="ring", value="mc_ring"),
            _c("effect_set", name="bgfx", **{"on": True, "value": "v1_ripple_orbs", "alpha": 55}),
            _c("lyric_style_set", **{"switch": "pop", "font_scale": 1.1}),
        ],
        "summary": ("主题=樱粉/暗；自动色调=开；全屏封面=pulse", "舞台=GMV角标·一侧律动 + 自动强度 1", "律动：beat_shake 0.25 + 外圈=mc_ring + 背景=v1_ripple_orbs(同心波纹) α55", "歌词=弹跳(pop) + 字号 1.1x"),
    },
    {
        "id": "retro_warm", "label": "复古/怀旧",
        "aliases": ("复古", "怀旧", "胶片", "老歌", "年代", "暖黄", "港风", "千禧", "retro", "vintage"),
        "keywords": ("复古", "怀旧", "胶片", "年代", "暖黄", "港风", "千禧"),
        "description": "暖金主题 + 黑胶封面 + 柔和扫色歌词 + 暖色流光",
        "commands": [
            _c("ui_set_theme", theme="ember", lum="dark"),
            _c("ui_set_appearance", key="auto_hue", value=True),
            _c("ui_set_appearance", key="cover_mode", value="vinyl"),
            _c("ui_set_appearance", key="fx_cover_mode", value="vinyl"),
            _c("ui_set_appearance", key="lyric_fill_mode", value="accent"),
            _c("ui_set_appearance", key="lyric_anim", value="slide"),
            _c("stage_set_layout", preset="immersive_ring"),
            _c("stage_auto_set", intensity=1),
            _c("effect_set", name="beat_shake", **{"on": True, "value": 0.2, "scene": "fs"}),
            _c("effect_set", name="ring", value="mc_ring"),
            _c("effect_set", name="bgfx", **{"on": True, "value": "wmp_dusk", "alpha": 50}),
            _c("lyric_style_set", **{"switch": "sweep", "font_scale": 1.05}),
        ],
        "summary": ("主题=暖金/暗；自动色调=开；封面=黑胶(vinyl)", "舞台=沉浸大封面·强外延律动 + 自动强度 1", "律动：beat_shake 0.2 + 外圈=mc_ring + 背景=wmp_dusk(暮色) α50", "歌词=扫色(sweep) + 滑动切句 + 字号 1.05x"),
    },
    {
        "id": "ocean_breeze", "label": "清爽/海风",
        "aliases": ("清爽", "海", "海风", "夏天", "清凉", "蓝色", "海边", "夏日", "清透"),
        "keywords": ("清爽", "海", "夏天", "清凉", "蓝", "夏日"),
        "description": "海盐主题 + 柔和声波 + 极光律动 + 淡入歌词",
        "commands": [
            _c("ui_set_theme", theme="ocean", lum="dark"),
            _c("ui_set_appearance", key="auto_hue", value=True),
            _c("ui_set_appearance", key="bg_mode", value="mv"),
            _c("ui_set_appearance", key="bg_blur", value=20),
            _c("ui_set_appearance", key="motion", value="auto"),
            _c("stage_set_layout", preset="gmv_badge"),
            _c("stage_auto_set", intensity=1),
            _c("effect_set", name="beat_shake", **{"on": True, "value": 0.2, "scene": "fs"}),
            _c("effect_set", name="ring", value="audio_smooth"),
            _c("effect_set", name="bgfx", **{"on": True, "value": "wmp_aurora", "alpha": 55}),
            _c("lyric_style_set", **{"switch": "fade", "font_scale": 1.05}),
        ],
        "summary": ("主题=海盐/暗；自动色调=开；网页背景=mv + 毛玻璃模糊 20", "舞台=GMV角标·一侧律动 + 自动强度 1", "律动：beat_shake 0.2 + 外圈=audio_smooth + 背景=wmp_aurora α55", "歌词=淡入(fade) + 字号 1.05x"),
    },
    {
        "id": "ktv_party", "label": "KTV/聚会",
        "aliases": ("ktv", "k歌", "聚会", "唱歌", "麦霸", "开唱", "派对", "合唱", "练歌"),
        "keywords": ("ktv", "k歌", "聚会", "唱歌", "麦霸", "合唱", "派对"),
        "description": "K 歌大字 + 卡拉OK扫色 + 注音/翻译开启 + 暖金律动",
        "commands": [
            _c("ui_set_theme", theme="crimson", lum="dark"),
            _c("ui_set_appearance", key="auto_hue", value=True),
            _c("ui_set_appearance", key="fx_bg_mode", value="mvblur"),
            _c("ui_set_appearance", key="motion", value="auto"),
            _c("stage_set_layout", preset="ktv_stage"),
            _c("stage_auto_set", intensity=2),
            _c("effect_set", name="beat_shake", **{"on": True, "value": 0.35, "scene": "fs"}),
            _c("effect_set", name="ring", value="mc_ring"),
            _c("lyric_style_set", layout="fill", **{"switch": "sweep", "font_scale": 1.35, "phonetic": True, "translate": True}),
        ],
        "summary": ("主题=绯红/暗；自动色调=开；全屏背景=mvblur", "舞台=K歌主场·大字外置封面 + 自动强度 2", "律动：beat_shake 0.35 + 外圈=mc_ring", "歌词=巨幕大字 + 逐字扫色(sweep) + 字号 1.35x + 注音/翻译 开"),
    },
    {
        "id": "reset_default", "label": "恢复自动/默认",
        "aliases": ("恢复默认", "还原", "重置", "reset", "default", "自动就好", "别折腾", "恢复自动"),
        "keywords": ("恢复", "还原", "重置", "默认", "自动"),
        "description": "舞台回到自动推荐、关手动律动覆盖、主题回随歌情绪、动效档 auto、歌词回 KTV MV 双行扫色",
        "commands": [
            _c("stage_set_layout", preset="auto"),
            _c("stage_auto_set", layout_auto=True, intensity=1, avoid=True),
            _c("ui_set_theme", theme="mood", lum="dark"),
            _c("ui_set_appearance", key="auto_hue", value=True),
            _c("ui_set_appearance", key="motion", value="auto"),
            _c("ui_set_appearance", key="bg_blur", value=0),
            _c("effect_set", name="beat_shake", **{"on": False}),
            _c("effect_set", name="beat_auto", **{"on": False, "value": 0.3}),
            _c("effect_set", name="ring", value="auto"),
            _c("effect_set", name="danmaku", **{"on": True}),
            _c("lyric_style_set", layout="mv", **{"switch": "sweep", "font_scale": 1.0}),
        ],
        "summary": ("舞台=auto（清手动锁定）+ 自动开关开/强度标准/封面避让开", "主题=随歌情绪(mood)/暗；自动色调=开；毛玻璃模糊=0；动效档=auto", "律动：beat_shake 关 + beat_auto 关 + 外圈=auto(恢复自动)；弹幕=开", "歌词=KTV MV 双行 + 扫色(sweep) + 字号 1.0x"),
    },
)
PRESET_BY_ID = {p["id"]: p for p in VISUAL_MOOD_PRESETS}

# ---- W54：复合场景预设「MV 画面」 ----------------------------------------------------
# 用户原话「我希望能在全屏界面看到 MV 画面，首页也是 / 我想看 MV 画面」→ 真实可执行的 MV 画面设置：
#   全屏：#fxStage 的「全屏画面/封面」= 纯 MV 画面（fx_cover_mode=mv，隐藏全屏封面）+ 全屏舞台背景 = 纯 MV 画面（fx_bg_mode=mv，不模糊）
#   首页：网页背景 = MV 视频（bg_mode=mv，模糊 MV 玻璃）+ 打开首页 MV 视频小窗（mv_window=true → #btnMv / enterMv(false)）
# 注意：lyric_layout=mv 只是 KTV 双行歌词版式，界面上不会多出任何 MV 画面 —— 本预设绝不使用它。
# 故意放在 VISUAL_MOOD_PRESETS 之外（EXTRA_PRESETS）：style_presets().count 仍为 12 套审美预设（旧回归断言不变），
# 但 style_mood(preset="mv_scene")、style_mood("我想看MV画面")、ui_apply_setting{id:"mv_scene", value:true} 都能用。
MV_SCENE_PRESET = {
    "id": "mv_scene", "label": "MV 画面（全屏+首页）",
    "aliases": ("mv画面", "看mv", "mv", "全屏mv", "首页mv", "纯mv画面", "mv视频", "mv小窗", "mv场景", "放mv", "mv模式", "视频画面"),
    "keywords": ("mv", "mv画面", "mv视频", "mv小窗"),
    "description": "全屏=纯 MV 画面（隐藏全屏封面 + 全屏舞台背景纯 MV，不模糊）；首页=网页背景改为 MV 视频（玻璃）+ 打开首页 MV 视频小窗",
    "commands": [
        _c("ui_set_appearance", key="fx_cover_mode", value="mv"),
        _c("ui_set_appearance", key="fx_bg_mode", value="mv"),
        _c("ui_set_appearance", key="bg_mode", value="mv"),
        _c("ui_set_appearance", key="mv_window", value=True),
    ],
    "summary": ("全屏画面：fx_cover_mode=mv（纯 MV 画面，不显示封面）+ fx_bg_mode=mv（全屏舞台背景=纯 MV 画面）",
                "首页：bg_mode=mv（网页背景=模糊 MV 视频）+ mv_window=true（打开首页 MV 视频小窗）",
                "不含 lyric_layout（mv 只是 KTV 双行歌词版式，不是 MV 画面）；不改 ui_zoom / 透明度等用户没提的设置"),
}
EXTRA_PRESETS = (MV_SCENE_PRESET,)
EXTRA_PRESET_BY_ID = {p["id"]: p for p in EXTRA_PRESETS}


def resolve_extra_preset(mood):
    """W54：MV 场景匹配（文本明确提到 mv / 视频画面 / MV小窗 才命中，绝不抢其它审美预设）。"""
    text = _clip(mood or "", 120)
    if not text:
        return None
    tl = text.lower()
    if "mv" in tl or "视频画面" in text or "mv小窗" in text:
        return MV_SCENE_PRESET
    return None


# 预设 id 常见别名（本地小模型常输出描述性英文 preset，如 high_energy / custom / neon）
PRESET_SYNONYMS = {
    "high_energy": "hype", "energetic": "hype", "hype_energy": "hype", "excited": "hype", "rock": "hype",
    "pink": "sweet_pink", "sweet": "sweet_pink", "cute": "sweet_pink", "girl": "sweet_pink",
    "heal": "soft_heal", "soft": "soft_heal", "warm": "soft_heal", "gentle": "soft_heal",
    "guofeng": "guofeng_ink", "ink": "guofeng_ink", "chinese": "guofeng_ink",
    "minimal": "minimal_focus", "focus": "minimal_focus", "clean": "minimal_focus", "study": "minimal_focus",
    "emo": "midnight_emo", "night": "midnight_emo", "sad": "midnight_emo", "midnight": "midnight_emo",
    "cyber": "cyberpunk", "neon": "cyberpunk", "futuristic": "cyberpunk",
    "retro": "retro_warm", "vintage": "retro_warm", "nostalgia": "retro_warm",
    "party": "ktv_party", "ktv": "ktv_party", "sing": "ktv_party",
    "ocean": "ocean_breeze", "sea": "ocean_breeze", "fresh": "ocean_breeze", "summer": "ocean_breeze",
    "rainbow_black": "kaleido_black", "colorful_black": "kaleido_black", "kaleidoscope": "kaleido_black",
    "rainbow": "kaleido_black", "black_rainbow": "kaleido_black",
    "reset": "reset_default", "default": "reset_default", "auto": "reset_default", "restore": "reset_default",
}

# 枚举值同义词（本地模型常把枚举说成描述性英文/中文 → 归一到白名单取值）
ENUM_SYNONYMS = {
    "lyric_layout": {"lr": ("lr", "dual", "dual_columns", "dual_column", "two_columns", "left_right", "side", "左右双栏", "双栏", "左右"),
                     "mv": ("mv", "ktv", "ktv_mv", "double_line", "two_line", "双行", "ktv双行", "两行"),
                     "fill": ("fill", "giant", "full", "screen", "大屏", "巨幕", "巨幕居中", "居中大字")},
    "lyric_switch": {"sweep": ("sweep", "karaoke", "kara", "扫色", "逐字", "卡拉ok"),
                     "fade": ("fade", "淡入", "渐显"),
                     "pop": ("pop", "bounce", "弹跳", "跳动"),
                     "glow": ("glow", "neon_glow", "neon", "辉光", "霓虹辉光", "霓虹", "发光"),
                     "none": ("none", "off", "no", "硬切", "无", "无特效", "关闭")},
    "theme": {"nebula": ("nebula", "星空", "星夜", "dark_blue"), "sakura": ("sakura", "樱粉", "粉", "pink"),
              "ocean": ("ocean", "海盐", "蓝", "blue"), "ember": ("ember", "暖金", "金", "warm", "gold"),
              "crimson": ("crimson", "绯红", "红", "red"), "mood": ("mood", "随歌情绪", "随歌", "情绪", "auto")},
    "lum": {"dark": ("dark", "暗", "深色", "暗色", "暗色模式"), "light": ("light", "亮", "浅色", "亮色")},
    "ring": {"auto": ("auto", "自动", "default"), "off": ("off", "none", "关", "关闭"),
             "ncs_neon": ("ncs_neon", "neon_ring", "霓虹圆环", "霓虹"),
             "mc_ring": ("mc_ring", "mc", "经典"), "audio_smooth": ("audio_smooth", "wave", "声波", "极光"),
             "avee_mirror": ("avee_mirror", "avee", "镜像"), "orbit_burst": ("orbit_burst", "particle", "粒子", "星环")},
    "bgfx": {"off": ("off", "none", "关", "关闭"), "gpt_iris_fluid": ("gpt_iris_fluid", "iris", "虹彩", "五彩", "rainbow"),
             "ncs_prism": ("ncs_prism", "prism", "棱镜"), "ncs_neon": ("ncs_neon", "neon"), "audio_smooth": ("audio_smooth", "wave", "声波"),
             "v2_beams": ("v2_beams", "beams", "激光"), "v2_smoke": ("v2_smoke", "smoke", "烟雾"), "v2_ridge": ("v2_ridge", "ridge", "山脊"),
             "wmp_aurora": ("wmp_aurora", "aurora", "极光"), "v1_ripple_orbs": ("v1_ripple_orbs", "ripple", "波纹"),
             "wmp_dusk": ("wmp_dusk", "dusk", "暮色"), "v1_kaleido": ("v1_kaleido", "kaleido", "万花筒")},
    "lyric_font": {"ktv": ("ktv", "琥珀", "ktv琥珀"), "hei": ("hei", "黑体"), "kai": ("kai", "楷体"), "li": ("li", "隶书"),
                   "yuan": ("yuan", "圆体"), "song": ("song", "宋体")},
    "repeat": {"all": ("all", "列表循环", "列表", "全部"), "one": ("one", "single", "单曲循环", "单曲"), "off": ("off", "none", "不循环", "关")},
    "tr_mode": {"stack": ("stack", "上下", "堆叠", "上下堆叠"), "replace": ("replace", "替换", "替换原文"),
                "side": ("side", "左右", "并排", "左右并排"), "inline": ("inline", "行内")},
    "motion": {"auto": ("auto", "自动"), "on": ("on", "开", "全开"), "reduced": ("reduced", "减弱", "低"), "off": ("off", "关", "关闭")},
    "danmaku_zone": {"band": ("band", "条带", "条带区"), "stage": ("stage", "舞台"), "off": ("off", "关", "关闭")},
    "stage_preset": {"auto": ("auto", "自动"), "mv_clean": ("mv_clean", "mv", "mv本位"), "gmv_badge": ("gmv_badge", "gmv", "角标"),
                     "ktv_stage": ("ktv_stage", "ktv", "k歌"), "stagger_lr": ("stagger_lr", "stagger", "左右错开", "错开"),
                     "immersive_ring": ("immersive_ring", "immersive", "沉浸", "大封面"), "minimal_side": ("minimal_side", "minimal", "极简")},
    "cover_mode": {"plain": ("plain", "纯封面", "封面"), "vinyl": ("vinyl", "黑胶", "唱片"), "cd": ("cd", "cd镜面"), "pulse": ("pulse", "律动", "仅律动")},
    "fx_cover_mode": {"mv": ("mv", "画面", "mv画面"), "plain": ("plain", "纯封面"), "vinyl": ("vinyl", "黑胶"), "cd": ("cd", "cd镜面"), "pulse": ("pulse", "律动")},
    "bg_mode": {"default": ("default", "默认"), "mv": ("mv", "mv画面"), "fx": ("fx", "特效", "特效背景"), "lyric": ("lyric", "歌词背景")},
    "fx_bg_mode": {"solid": ("solid", "纯色", "黑底", "纯黑"), "mv": ("mv",), "mvblur": ("mvblur", "模糊mv", "模糊mv画面", "blur"), "wallpaper": ("wallpaper", "壁纸")},
    "lyric_fill_mode": {"accent": ("accent", "高亮色", "主题高亮色"), "theme": ("theme", "情绪色", "情绪色反色"), "custom": ("custom", "自选色", "特定颜色"), "invert": ("invert", "反色")},
    "lyric_anim": {"fade": ("fade", "淡入"), "none": ("none", "无"), "rise": ("rise", "上浮", "上升"), "blur": ("blur", "模糊", "虚化"), "slide": ("slide", "滑动")},
    "ai_budget": {"auto": ("auto", "自动"), "eco": ("eco", "省流", "经济"), "balanced": ("balanced", "均衡", "平衡"), "quality": ("quality", "质量", "高质")},
}


def _ui_clean(action, args):
    """用 ui_bridge_api.clean_action 校验（与入队同一套白名单规则）；模块不可用时回退为仅透传。"""
    try:
        import ui_bridge_api as _uib  # type: ignore
        clean, err = _uib.clean_action(action, args)
        if err:
            return None, "%s: %s" % (err[0], err[1])
        return clean, None
    except Exception:
        return dict(args or {}), None


def resolve_preset(mood):
    """把模糊描述解析为预设：长别名优先 + 关键词计分。"""
    text = _clip(mood or "", 120)
    if not text:
        return None, 0
    tl = text.lower()
    best, best_score = None, 0
    for p in VISUAL_MOOD_PRESETS:
        sc = 0
        for a in p["aliases"]:
            al = a.lower()
            if al and al in tl:
                sc = max(sc, len(al) * 2 + (6 if tl == al else 0))
        for kw in p.get("keywords") or ():
            if kw and kw.lower() in tl:
                sc += 1
        if sc > best_score:
            best, best_score = p, sc
    return best, best_score


def style_presets():
    return {"ok": True, "version": VERSION, "count": len(VISUAL_MOOD_PRESETS),
            "presets": [{"id": p["id"], "label": p["label"], "aliases": list(p["aliases"][:6]),
                         "description": p["description"], "steps": len(p["commands"]), "summary": list(p["summary"])}
                        for p in VISUAL_MOOD_PRESETS],
            # W54：复合场景预设（不计入 12 套审美预设的 count；同样经 style_mood / POST /api/mood/style/apply 执行）
            "extra": [{"id": p["id"], "label": p["label"], "aliases": list(p["aliases"][:8]),
                       "description": p["description"], "steps": len(p["commands"]), "summary": list(p["summary"])}
                      for p in EXTRA_PRESETS],
            "note": "每套预设由 ui_bridge 既有动作组成（ui_set_theme/ui_set_appearance/stage_set_layout/stage_auto_set/effect_set/lyric_style_set）；POST /api/mood/style/apply {mood} 执行。extra 为复合场景预设（mv_scene=MV 画面：全屏纯 MV + 首页 MV 背景 + 首页 MV 小窗）。"}


def style_mood(mood="", apply=True, wait_s=0.0, preset=None):
    """审美模糊指令 → 预设 → 逐条白名单校验 → （apply 时）经 UI 指令桥入队 → 返回逐项变更。"""
    p = None
    preset_note = ""
    if preset:
        pkey = str(preset).strip().lower()
        p = PRESET_BY_ID.get(pkey)
        if p is None and pkey in EXTRA_PRESET_BY_ID:
            p = EXTRA_PRESET_BY_ID[pkey]
            preset_note = "W54：preset「%s」为复合场景预设「%s」" % (preset, p["label"])
        if p is None and pkey in PRESET_SYNONYMS:
            p = PRESET_BY_ID.get(PRESET_SYNONYMS[pkey])
            if p is not None:
                preset_note = "preset「%s」按别名归一到 %s" % (preset, p["id"])
        if p is None:
            # preset 不认识（本地小模型常输出 custom/high_energy 等）→ 回退用 mood 文本解析
            p2 = resolve_extra_preset(mood) if mood else None
            sc = 1 if p2 is not None else 0
            if p2 is None:
                p2, sc = resolve_preset(mood) if mood else (None, 0)
            if p2 is not None:
                p = p2
                preset_note = "preset「%s」不在预设表，已按 mood 文本解析为 %s" % (preset, p2["id"])
            else:
                return {"ok": False, "error": "unknown_preset", "preset": _clip(preset, 40),
                        "supported": [{"id": x["id"], "label": x["label"]} for x in VISUAL_MOOD_PRESETS],
                        "hint": "preset 只能是上面支持的 id；或改用 mood 传中文描述（如「五彩斑斓的黑」）"}
    else:
        p = resolve_extra_preset(mood)
        if p is not None:
            preset_note = "W54：按 MV 关键词命中复合场景预设「%s」" % p["label"]
        else:
            p, sc = resolve_preset(mood)
        if p is None:
            return {"ok": False, "error": "unknown_mood",
                    "hint": "未识别的审美/氛围描述；可换用已支持的说法，或直接用 ui_set_theme / ui_set_appearance / effect_set / lyric_style_set 逐项设置",
                    "supported": [{"id": x["id"], "label": x["label"], "aliases": list(x["aliases"][:5])} for x in VISUAL_MOOD_PRESETS]}
    changes, bad = [], []
    for cmd in p["commands"]:
        clean, err = _ui_clean(cmd["action"], dict(cmd["args"]))
        if err:
            bad.append({"action": cmd["action"], "args": cmd["args"], "error": err})
            continue
        changes.append({"action": cmd["action"], "args": clean})
    if bad and not changes:
        return {"ok": False, "error": "preset_invalid", "detail": bad[:3], "preset": {"id": p["id"], "label": p["label"]}}
    out = {"ok": True, "version": VERSION, "mood": _clip(mood or p["label"], 60),
           "preset": {"id": p["id"], "label": p["label"], "description": p["description"]},
           "summary": list(p["summary"]), "changes": changes, "invalid_steps": bad,
           "applied": False, "results": []}
    if preset_note:
        out["preset_note"] = preset_note
    if apply is not True:
        out["dry_run"] = True
        out["note"] = "未执行（apply=false）：以上为将应用的设置项；如要生效把 apply 设为 true"
        return out
    results = []
    total_wait = max(0.0, min(8.0, float(wait_s or 0)))
    for idx, ch in enumerate(changes):
        w = total_wait if idx == len(changes) - 1 else 0.0
        r = dispatch_ui(ch["action"], ch["args"], wait_s=w)
        results.append({"action": ch["action"], "args": ch["args"], "ok": bool(r.get("ok")),
                        "ui_id": r.get("ui_id"), "queued": bool(r.get("queued")), "executed": bool(r.get("executed")),
                        "error": r.get("error") or ""})
    if total_wait > 0 and results:
        # W54：只有最后一步带 wait 唤醒前端；前端执行完后把前面几步（之前只入队）的真实回执一并收回来
        _dl = time.time() + 1.5
        for x in results:
            if x.get("ok") and x.get("queued") and not x.get("executed") and x.get("ui_id") and time.time() < _dl:
                _rr = ui_wait_result(x["ui_id"], max(0.05, _dl - time.time()))
                if _rr.get("executed"):
                    x["executed"] = True
                    x["queued"] = False
                    x["ok"] = bool(_rr.get("ok"))
                    if not x["ok"]:
                        x["error"] = _rr.get("error") or "frontend_command_failed"
    ok_n = sum(1 for r in results if r["ok"])
    out["results"] = results
    out["applied"] = ok_n > 0
    out["applied_count"] = ok_n
    out["queued_count"] = len(results)
    out["note"] = ("已入队 %d 项视觉设置（前端 #bmUiBridgeJs 轮询到按顺序执行并回写结果）" % ok_n) if ok_n else "入队失败"
    return out


# ===========================================================================
# 7. 深层设置目录（settings_catalog / apply_setting）
# ===========================================================================
def _E(id, zh, group, aliases, value_type, values=None, current=None, current_key=None,
       command=None, pref_key=None, mcp_tool=None, mcp_args=None, note="", how_get=""):
    return {"id": id, "zh": zh, "group": group, "aliases": list(aliases), "value_type": value_type,
            "values": values, "current": current, "current_key": current_key, "command": command,
            "pref_key": pref_key, "mcp_tool": mcp_tool, "mcp_args": mcp_args, "note": note, "how_get": how_get}


def _build_catalog():
    cat = [
        # ---- 外观/主题 ----
        _E("theme", "主题配色", "外观/主题", ["主题", "配色", "颜色主题", "皮肤", "theme"], "enum",
           ["nebula", "sakura", "ocean", "ember", "crimson", "mood"], current_key="bm_theme",
           command={"action": "ui_set_theme", "args": {}, "value_key": "theme"},
           note="nebula星夜/sakura樱粉/ocean海盐/ember暖金/crimson绯红/mood随歌情绪"),
        _E("lum", "亮暗模式（深色/浅色）", "外观/主题", ["亮暗", "深色", "浅色", "暗色模式", "深色模式", "亮度", "dark", "light"], "enum",
           ["dark", "light"], current_key="bm_lum",
           command={"action": "ui_set_theme", "args": {}, "value_key": "lum"}, note="dark 暗色 / light 亮色"),
        _E("cover_mode", "首页封面形态", "外观/主题", ["封面形态", "首页封面", "封面样式", "黑胶", "CD", "唱片"], "enum",
           ["plain", "vinyl", "cd", "pulse"], current_key="bm_cover_mode",
           command={"action": "ui_set_appearance", "args": {"key": "cover_mode"}, "value_key": "value"},
           note="plain纯封面/vinyl黑胶/cd CD镜面/pulse仅律动"),
        _E("fx_cover_mode", "全屏封面形态", "外观/主题", ["全屏封面", "舞台封面", "全屏画面", "全屏MV画面", "MV画面", "纯MV画面", "看MV"], "enum",
           ["mv", "plain", "vinyl", "cd", "pulse"], current_key="bm_fx_cover_mode",
           command={"action": "ui_set_appearance", "args": {"key": "fx_cover_mode"}, "value_key": "value"},
           note="mv=纯 MV 画面（不显示封面，全屏直接看 MV）/ plain纯封面 / vinyl黑胶 / cd CD镜面 / pulse仅律动；「想看 MV 画面」优先 ui_apply_setting{id:'mv_scene', value:true}（一键复合场景）"),
        _E("bg_mode", "网页背景来源", "外观/主题", ["网页背景", "页面背景", "背景图", "首页背景", "首页MV", "首页MV画面", "MV背景", "MV视频背景", "背景视频"], "enum",
           ["default", "mv", "fx", "lyric"], current_key="bm_bg_mode",
           command={"action": "ui_set_appearance", "args": {"key": "bg_mode"}, "value_key": "value"},
           note="default默认(渐变底色)/mv=网页背景显示 MV 视频（首页可见，模糊玻璃程度由 bg_blur 控制）/fx特效背景/lyric歌词背景"),
        _E("fx_bg_mode", "全屏舞台背景", "外观/主题", ["全屏背景", "舞台背景", "背景模糊", "毛玻璃背景", "全屏MV", "全屏MV画面", "全屏背景MV", "MV舞台背景"], "enum",
           ["solid", "mv", "mvblur", "wallpaper"], current_key="bm_fx_bg",
           command={"action": "ui_set_appearance", "args": {"key": "fx_bg_mode"}, "value_key": "value"},
           note="solid主题渐变(深黑底)/mv=纯 MV 画面(不模糊，全屏看 MV 画面)/mvblur毛玻璃MV/wallpaper壁纸"),
        _E("bg_blur", "毛玻璃模糊强度", "外观/主题", ["毛玻璃", "背景模糊", "模糊", "虚化", "磨砂", "背景虚化", "blur", "blur_level", "bg_blur_level"], "int",
           [0, 60], current_key="bm_bg_blur",
           command={"action": "ui_set_appearance", "args": {"key": "bg_blur"}, "value_key": "value"},
           note="0~60（0=不模糊，越大越糊）；对应设置「毛玻璃模糊 #rngBgBlur」"),
        _E("auto_hue", "自动色调背景（随歌变色）", "外观/主题", ["自动色调", "随歌变色", "自动变色", "色调"], "bool",
           None, current_key="bm_auto_hue",
           command={"action": "ui_set_appearance", "args": {"key": "auto_hue"}, "value_key": "value"},
           note="开启后按歌曲音色/情绪自动切换配色，是做「五彩斑斓」的关键项"),
        _E("ui_trans_anim", "切换过渡动画", "外观/主题", ["过渡动画", "转场", "切换动画"], "bool",
           None, current_key="bm_ui_trans_anim",
           command={"action": "ui_set_appearance", "args": {"key": "ui_trans_anim"}, "value_key": "value"}),
        _E("motion", "动效档（减弱动效）", "外观/主题", ["动效", "减弱动效", "动画强度", "省电动效", "motion"], "enum",
           ["auto", "on", "reduced", "off"], current_key="bm_motion_theme_v1.motion",
           command={"action": "ui_set_appearance", "args": {"key": "motion"}, "value_key": "value"},
           note="auto自动/on全开/reduced减弱/off关闭"),
        _E("ui_zoom", "界面缩放", "外观/主题", ["界面缩放", "缩放", "放大界面", "缩小界面", "界面大小", "zoom", "ui_scale"], "float",
           [0.8, 1.3], current_key="bm_ui_zoom",
           command={"action": "ui_set_appearance", "args": {"key": "ui_zoom"}, "value_key": "value"},
           note="0.8~1.3（0.05 档）；对应外观「界面缩放 #rngUiZoom」"),
        _E("ui_opacity", "界面文字透明度（首页）", "外观/主题", ["界面文字透明度", "界面透明度", "界面透明", "窗口透明度", "ui透明"], "float",
           [0.5, 1], current_key="bm_ui_text_opacity",
           command={"action": "ui_set_appearance", "args": {"key": "ui_opacity"}, "value_key": "value"},
           note="0.5~1（0.05 档）；只作用于首页界面文字（#nowTitle/#nowSub/.side-sec/.qrow/.cm-item，#rngUiOpacity）。要让「首页+全屏的面板/卡片/界面」整体变透明用 ui_panel_opacity；歌词透明用 lyric_opacity；舞台背景律动透明用 bgfx_alpha"),
        _E("ui_panel_opacity", "界面面板不透明度（首页+全屏）", "外观/主题",
           ["面板不透明度", "面板透明度", "面板透明", "卡片透明度", "卡片背景透明度", "界面变透明", "背景可见度", "背景可见",
            "全屏透明度", "首页透明度", "调低透明度", "调低界面透明度", "玻璃透明度", "磨砂透明度", "透明度", "面板", "玻璃", "磨砂",
            "opacity", "transparency", "panel_opacity", "ui_panel_opacity", "card_alpha"], "int",
           [0, 100], current=None,
           command={"action": "ui_set_appearance", "args": {"key": "ui_panel_opacity"}, "value_key": "value"},
           note="0~100（5 档；100=最实，默认约 78；数值越低界面越透明）。唯一同时作用于首页与全屏的面板/卡片/歌词框底色透明度：前端首页顶栏「背景可见」与全屏「背景可见」= 100-该值（__bmW27UiFix.setVisibility(100-v) → __bmW1Alpha cardBg+lyrBg + --bm-w29-panel-k）。用户说「把首页和全屏的界面调低透明度」只改这一项，不要动 ui_zoom / lyric_layout 等无关设置"),
        _E("mv_scene", "MV 画面场景（全屏+首页）", "外观/主题",
           ["MV画面", "看MV", "MV视频", "纯MV画面", "全屏MV", "首页MV", "MV场景", "MV小窗", "放MV", "mv", "mv_scene", "视频画面"], "bool",
           None, current=None,
           command=[{"action": "ui_set_appearance", "args": {"key": "fx_cover_mode", "value": "mv"}},
                    {"action": "ui_set_appearance", "args": {"key": "fx_bg_mode", "value": "mv"}},
                    {"action": "ui_set_appearance", "args": {"key": "bg_mode", "value": "mv"}},
                    {"action": "ui_set_appearance", "args": {"key": "mv_window", "value": True}}],
           note="复合场景预设（只支持 value=true）：全屏=纯 MV 画面（fx_cover_mode=mv 隐藏全屏封面 + fx_bg_mode=mv 舞台背景纯 MV）；首页=网页背景 MV 视频（bg_mode=mv）+ 打开首页 MV 视频小窗（mv_window=true）。用户说「想看 MV / 全屏放 MV / 首页也放 MV / 背景视频」用本项；lyric_layout=mv 只是 KTV 双行歌词版式，不是 MV 画面"),
        # ---- 歌词 ----
        _E("lyric_layout", "歌词版式（显示方式）", "歌词", ["歌词版式", "歌词布局", "字幕版式", "显示方式", "双行", "双栏", "巨幕", "k歌", "layout_mode", "lyric_display", "display_mode"], "enum",
           ["mv", "lr", "fill"], current_key="bm_ktv_w26_lyric.mode",
           command={"action": "lyric_style_set", "args": {}, "value_key": "layout"},
           note="mv=KTV MV双行 / lr=左右双栏大字 / fill=巨幕居中"),
        _E("lyric_switch", "歌词换句特效", "歌词", ["歌词特效", "字幕特效", "换句特效", "扫色", "卡拉ok", "ktv字幕", "淡入", "弹跳", "辉光", "switch", "switch_mode", "lyric_effect", "lyric_fx"], "enum",
           ["sweep", "fade", "pop", "glow", "none"], current_key="bm_ktv_w26_lyric.fx",
           command={"action": "lyric_style_set", "args": {}, "value_key": "switch"},
           note="sweep逐字卡拉OK扫色/fade整句淡入/pop弹跳/glow霓虹辉光/none硬切无特效"),
        _E("lyric_font_scale", "歌词字号倍率", "歌词", ["歌词字号", "字号", "字体大小", "大字", "小字", "放大歌词", "font_scale", "lyric_scale", "lyric_font_size"], "float",
           [0.8, 1.8], current_key="bm_lyric_scale",
           command={"action": "lyric_style_set", "args": {}, "value_key": "font_scale"}, note="0.8~1.8（0.1 档）"),
        _E("lyric_hidden", "隐藏歌词", "歌词", ["隐藏歌词", "关闭歌词", "显示歌词", "歌词显隐"], "bool",
           None, current_key="bm_lyric_hidden",
           command={"action": "lyric_style_set", "args": {}, "value_key": "hidden"}, note="true=隐藏歌词 / false=显示"),
        _E("lyric_phonetic", "歌词注音（拼音/假名）", "歌词", ["注音", "拼音", "假名", "注音开关"], "bool",
           None, current_key="bm_phonetic_on",
           command={"action": "lyric_style_set", "args": {}, "value_key": "phonetic"}),
        _E("lyric_translate", "歌词翻译", "歌词", ["翻译", "歌词翻译", "译文", "双语歌词"], "bool",
           None, current_key="bm_tr_on",
           command={"action": "lyric_style_set", "args": {}, "value_key": "translate"}),
        _E("lyric_trad", "繁简转换", "歌词", ["繁简", "繁体", "简体", "繁简转换"], "bool",
           None, current_key="bm_ktv_trad",
           command={"action": "lyric_style_set", "args": {}, "value_key": "trad"}),
        _E("lyric_stroke", "歌词描边粗细（px）", "歌词", ["歌词描边", "描边", "描边粗细", "外描边", "描边大小", "stroke", "stroke_width", "lyric_stroke_width"], "float",
           [0, 20], current_key="bm_fx_lyr_cfg.stroke",
           command={"action": "ui_set_appearance", "args": {"key": "lyric_stroke"}, "value_key": "value"},
           note="0~20px（0.5 档）；对应字体设置面板「外描边粗细 #fltStroke」"),
        _E("lyric_opacity", "歌词不透明度（%）", "歌词", ["歌词透明度", "歌词不透明度", "歌词透明", "字幕透明"], "int",
           [10, 100], current_key="bm_fx_lyr_cfg.opacity",
           command={"action": "ui_set_appearance", "args": {"key": "lyric_opacity"}, "value_key": "value"},
           note="10~100（5 档）；对应「不透明度 #fltOpacity」"),
        _E("lyric_pos", "歌词上下位置", "歌词", ["歌词位置", "歌词高度", "歌词上下", "字幕位置"], "int",
           [0, 85], current_key="bm_fx_lyr_cfg.posV",
           command={"action": "ui_set_appearance", "args": {"key": "lyric_pos"}, "value_key": "value"},
           note="0~85（0=自动）；对应「上下位置 #fltPos」"),
        _E("lyric_font", "歌词字体", "歌词", ["歌词字体", "字体", "楷体", "黑体", "宋体", "圆体", "隶书"], "enum",
           ["ktv", "hei", "kai", "li", "yuan", "song"], current=None,
           command={"action": "ui_set_appearance", "args": {"key": "lyric_font"}, "value_key": "value"},
           note="ktv=KTV琥珀 / hei=黑体 / kai=楷体 / li=隶书 / yuan=圆体 / song=宋体；对应 #selKtvFont"),
        _E("lyric_fill_mode", "歌词填色方式", "歌词", ["填色", "歌词颜色", "歌词配色", "渐变", "反色"], "enum",
           ["accent", "theme", "custom", "invert"], current_key="bm_lyr_fill_mode",
           command={"action": "ui_set_appearance", "args": {"key": "lyric_fill_mode"}, "value_key": "value"},
           note="accent主题高亮色/theme情绪色反色(随音频情绪变色)/custom自选色/invert反色"),
        _E("lyric_anim", "歌词切句动效", "歌词", ["切句动效", "歌词过渡", "切句动画"], "enum",
           ["fade", "none", "rise", "blur", "slide"], current_key="bm_fx_lyric_anim",
           command={"action": "ui_set_appearance", "args": {"key": "lyric_anim"}, "value_key": "value"}),
        _E("ktv_lyric_on", "KTV 歌词总开关", "歌词", ["ktv歌词", "k歌歌词", "大歌词模式"], "bool",
           None, current_key="bm_ktv_lyric_on", mcp_tool="set_ui_pref", mcp_args={"key": "bm_ktv_lyric_on"},
           pref_key="bm_ktv_lyric_on", note="持久化偏好键；写入后下次加载/刷新生效"),
        # ---- 舞台/律动/特效/弹幕 ----
        _E("stage_preset", "舞台布局预设", "舞台/律动", ["舞台布局", "舞台", "布局", "舞台预设", "镜头"], "enum",
           ["auto", "mv_clean", "gmv_badge", "ktv_stage", "stagger_lr", "immersive_ring", "minimal_side"], current=None,
           command={"action": "stage_set_layout", "args": {}, "value_key": "preset"},
           note="auto自动推荐/mv_clean MV本位/gmv_badge 角标/ktv_stage K歌大字/stagger_lr 左右错开/immersive_ring 沉浸大封面/minimal_side 极简分置",
           how_get="实时值见 ui_get_state 或 stage_get_state"),
        _E("stage_auto_layout", "自动舞台（自动切布局）", "舞台/律动", ["自动舞台", "自动切换舞台", "自动布局"], "bool",
           None, current=None, current_key="bm_stageauto_w24_v1.layoutAuto",
           command={"action": "stage_auto_set", "args": {}, "value_key": "layout_auto"},
           how_get="实时值见 stage_get_state(intensity/layoutAuto)"),
        _E("stage_intensity", "舞台画面强度", "舞台/律动", ["画面强度", "舞台强度", "强度"], "int",
           [0, 2], None, current_key="bm_stageauto_w24_v1.intensity",
           command={"action": "stage_auto_set", "args": {}, "value_key": "intensity"},
           note="0 低(收敛) / 1 标准 / 2 高(丰富)", how_get="实时值见 stage_get_state"),
        _E("stage_avoid", "封面避让（避开人物/字幕）", "舞台/律动", ["封面避让", "避让", "避开头像"], "bool",
           None, None, current_key="bm_stageauto_w24_v1.avoidOn",
           command={"action": "stage_auto_set", "args": {}, "value_key": "avoid"}),
        _E("stage_genre_enabled", "按音乐风格自动选舞台", "舞台/律动", ["音乐风格", "风格选舞台", "风格舞台"], "bool",
           None, None, command={"action": "stage_genre_config", "args": {}, "value_key": "enabled"}),
        _E("stage_genre_allow_llm", "低置信时允许小模型复核风格", "AI 能力", ["小模型复核", "风格复核", "llm风格"], "bool",
           None, None, command={"action": "stage_genre_config", "args": {}, "value_key": "allow_llm"}),
        _E("beat_shake", "动次打次（律动抖动）开关", "舞台/律动", ["动次打次", "律动", "抖动", "节拍抖动", "震动"], "bool",
           None, None, current_key="bm_w25_beatfx.fs.enabled",
           command={"action": "effect_set", "args": {"name": "beat_shake", "scene": "fs"}, "value_key": "on"},
           note="全屏舞台抖动开关；强度用 beat_strength 调整"),
        _E("beat_strength", "律动抖动强度", "舞台/律动", ["律动强度", "抖动强度", "动次打次强度"], "float",
           [0, 1], None, current_key="bm_w25_beatfx.fs.strength",
           command={"action": "effect_set", "args": {"name": "beat_shake", "scene": "fs"}, "value_key": "value"},
           note="0~1（自动同时打开 beat_shake 开关）"),
        _E("beat_auto", "动效自动挡开关", "舞台/律动", ["动效自动", "自动律动", "自动抖动"], "bool",
           None, None, command={"action": "effect_set", "args": {"name": "beat_auto"}, "value_key": "on"}),
        _E("ring", "外圈环绕律动样式", "舞台/律动", ["外圈", "环绕", "光环", "圆环", "律动环"], "enum",
           ["auto", "off", "mc_ring", "ncs_neon", "avee_mirror", "audio_smooth", "orbit_burst"], None,
           current_key="bm_w15e_autopreset_manual_v1.ring.value",
           command={"action": "effect_set", "args": {"name": "ring"}, "value_key": "value"},
           note="auto恢复自动/off关闭；或样式 id：mc_ring/ncs_neon/avee_mirror/audio_smooth/orbit_burst"),
        _E("bgfx", "舞台背景律动样式", "舞台/律动", ["背景律动", "舞台律动", "背景特效", "背景流光", "频谱背景"], "enum",
           ["off", "audio_smooth", "ncs_neon", "avee_mirror", "gpt_iris_fluid", "gpt_holo_core", "ncs_prism", "v2_beams", "v2_smoke", "v2_ridge", "v1_kaleido", "wmp_aurora", "v1_ripple_orbs", "wmp_dusk"], None,
           current_key="bm_w15e_autopreset_manual_v1.bgfx.style",
           command={"action": "effect_set", "args": {"name": "bgfx"}, "value_key": "value"},
           note="传样式 id；\"off\" 等价关闭"),
        _E("bgfx_alpha", "舞台背景律动透明度", "舞台/律动", ["背景律动透明", "律动透明度"], "int",
           [10, 100], None, current_key="bm_w15e_autopreset_manual_v1.bgfx.alpha",
           command={"action": "effect_set", "args": {"name": "bgfx", "on": True}, "value_key": "alpha"},
           note="10~100"),
        _E("danmaku", "弹幕开关", "特效/弹幕", ["弹幕", "弹幕开关", "弹幕显示", "关弹幕", "开弹幕", "danmaku_on", "barrage"], "bool",
           None, current_key="bm_dm_cfg.on",
           command={"action": "effect_set", "args": {"name": "danmaku"}, "value_key": "on"}),
        _E("danmaku_zone", "弹幕区域", "特效/弹幕", ["弹幕区", "弹幕位置", "弹幕范围"], "enum",
           ["band", "stage", "off"], None, command={"action": "effect_set", "args": {"name": "danmaku_zone"}, "value_key": "value"},
           note="band 条带区 / stage 舞台 / off 关闭"),
        # ---- 播放/音量 ----
        _E("auto_volume", "自动音量（响度平衡）", "播放/音量", ["自动音量", "响度平衡", "音量平衡", "音量自动", "autovol", "auto_vol", "响度", "loudness"], "bool",
           None, current_key="bm_autovol_v1",
           command={"action": "ui_set_appearance", "args": {"key": "auto_volume"}, "value_key": "value"},
           note="开启后自动监听响度把不同视频/歌曲统一到同一水平（前端 window.__bmAutoVol）"),
        _E("shuffle", "随机播放", "播放/音量", ["随机", "随机播放", "shuffle"], "bool",
           None, current_key="bm_shuffle",
           command={"action": "play_control", "args": {"action": "shuffle"}, "value_key": "value"}),
        _E("repeat", "循环模式", "播放/音量", ["循环", "单曲循环", "列表循环", "repeat"], "enum",
           ["all", "one", "off"], current_key="bm_repeat",
           command={"action": "play_control", "args": {"action": "repeat"}, "value_key": "value"},
           note="all 列表循环 / one 单曲 / off 不循环"),
        _E("volume", "音量", "播放/音量", ["音量", "声音大小", "调小", "调大", "volume"], "float",
           [0, 1], current_key="bm_volume",
           command={"action": "play_control", "args": {"action": "volume"}, "value_key": "value"}, note="0~1"),
        # ---- 持久化偏好键（ui_prefs，仅白名单） ----
        _E("show_credit_lines", "显示作词/作曲署名行", "偏好（持久化）", ["署名行", "制作人名单", "作词作曲", "credit", "署名"], "bool",
           None, current_key="bm_show_credit_lines", mcp_tool="set_ui_pref", mcp_args={"key": "bm_show_credit_lines"},
           pref_key="bm_show_credit_lines", note="写入 ui_prefs.json，下次加载/刷新生效"),
        _E("av_offset", "音画偏移（秒）", "偏好（持久化）", ["音画偏移", "音画同步", "延迟", "口型偏移", "av偏移"], "float",
           [-5.0, 5.0], current_key="bm_av_offset", mcp_tool="set_ui_pref", mcp_args={"key": "bm_av_offset"},
           pref_key="bm_av_offset", note="-5~5 秒"),
        _E("ktv_offset", "歌词偏移（秒）", "偏好（持久化）", ["歌词偏移", "歌词提前", "歌词延后", "歌词延迟", "字幕偏移"], "float",
           [-10.0, 10.0], current_key="bm_ktv_offset", mcp_tool="set_ui_pref", mcp_args={"key": "bm_ktv_offset"},
           pref_key="bm_ktv_offset", note="-10~10 秒"),
        _E("tr_mode", "翻译显示方式", "偏好（持久化）", ["翻译显示方式", "翻译排版", "双语排版", "译文方式"], "enum",
           ["stack", "replace", "side", "inline"], current_key="bm_tr_mode", mcp_tool="set_ui_pref", mcp_args={"key": "bm_tr_mode"},
           pref_key="bm_tr_mode", note="stack 上下堆叠 / replace 替换原文 / side 左右并排 / inline 行内"),
        _E("sid_auto_lyric", "识曲后自动找词", "偏好（持久化）", ["识曲自动找词", "自动找词", "自动匹配歌词"], "bool",
           None, current_key="bm_sid_auto_lyric", mcp_tool="set_ui_pref", mcp_args={"key": "bm_sid_auto_lyric"},
           pref_key="bm_sid_auto_lyric"),
        _E("sid_auto_pf", "识曲后自动注音", "偏好（持久化）", ["识曲自动注音", "自动注音", "自动拼音"], "bool",
           None, current_key="bm_sid_auto_pf", mcp_tool="set_ui_pref", mcp_args={"key": "bm_sid_auto_pf"},
           pref_key="bm_sid_auto_pf"),
        # ---- AI 能力（仅提示走 MCP/面板，不在本模块直接改） ----
        _E("ai_prefer_local", "优先本地模型（省在线费用）", "AI 能力", ["优先本地", "本地优先", "省费用", "prefer_local"], "bool",
           None, None, mcp_tool="set_prefer_local", mcp_args={"on": True},
           note="由 AI 能力面板或 MCP 工具 set_prefer_local 调整；本模块不直接改 AI 选型"),
        _E("ai_budget", "AI 预算档", "AI 能力", ["预算", "预算档", "省流", "质量档", "budget"], "enum",
           ["auto", "eco", "balanced", "quality"], None, mcp_tool="set_ai_budget", mcp_args={"budget": "auto"},
           note="由 MCP 工具 set_ai_budget 调整"),
        _E("ai_provider_order", "模型选型顺序", "AI 能力", ["选型顺序", "模型顺序", "provider顺序"], "text",
           None, None, mcp_tool="set_provider_order", mcp_args={"order": ["local_qwen35_2b"]},
           note="由 MCP 工具 set_provider_order 调整"),
    ]
    for e in cat:
        e["apply_via"] = "ui" if e.get("command") else ("pref" if e.get("pref_key") else "mcp_tool")
    return cat


def _catalog_with_current():
    cat = _build_catalog()
    prefs = _load_prefs()
    for e in cat:
        ck = e.get("current_key")
        if ck and e.get("current") is None:
            if "." in ck:
                base, sub = ck.split(".", 1)
                v = _pref_path_value(base, sub)
            else:
                v = prefs.get(ck)
                v = _decode_pref(v) if ck in prefs else None
            if isinstance(v, str) and v.lower() in ("true", "false"):
                v = v.lower() == "true"
            if e["value_type"] == "bool" and isinstance(v, (int, float)) and v in (0, 1):
                v = bool(v)
            if e["value_type"] == "bool" and isinstance(v, str) and v.strip() in ("0", "1"):
                v = v.strip() == "1"
            if isinstance(v, str) and e["value_type"] in ("int", "float"):
                try:
                    v = float(v) if "." in v else int(float(v))
                except Exception:
                    pass
            e["current"] = v
    return cat


def _public_setting(e, with_current=True):
    d = {"id": e["id"], "zh": e["zh"], "group": e["group"], "aliases": e["aliases"][:6],
         "value_type": e["value_type"], "values": e["values"], "apply_via": e["apply_via"], "note": e["note"]}
    if with_current:
        d["current"] = e.get("current")
        if e.get("current_key"):
            d["current_key"] = e["current_key"]
    if e["apply_via"] == "ui":
        cmds = e["command"] if isinstance(e["command"], list) else [e["command"]]
        d["commands"] = [{"action": c["action"], "args": dict(c["args"]), "value_key": c.get("value_key")} for c in cmds]
        d["how"] = "POST /api/mood/settings/apply {id, value} 或 ui 指令桥 %s；MCP: ui_set_appearance/lyric_style_set/effect_set/ui_set_theme/stage_* / set_ui_pref"
    elif e["apply_via"] == "pref":
        d["pref_key"] = e["pref_key"]
        d["how"] = "POST /api/mood/settings/apply {id, value}（写 ui_prefs.json，刷新/下次加载生效）；MCP: set_ui_pref{key:\"%s\"}" % e["pref_key"]
    else:
        d["mcp_tool"] = e.get("mcp_tool")
        d["mcp_args"] = e.get("mcp_args")
        d["how"] = "仅可通过 MCP 工具 %s（或 AI 能力面板）调整；本模块不代改" % e.get("mcp_tool")
    if e.get("how_get"):
        d["how_get"] = e["how_get"]
    return d


# W54：关键词 → 真实设置项路由（ui_search_setting 返回，系统提示同规则；防止把 lyric_layout=mv 当 MV 画面、把 ui_zoom 当透明度）
SETTING_KEYWORD_ROUTES = (
    {"topic": "MV画面", "match": ("mv", "画面", "视频", "背景视频", "mv视频", "mv背景", "小窗"),
     "use": ["mv_scene（复合场景，value=true：全屏纯 MV 画面 + 首页 MV 背景 + 首页 MV 小窗）",
             "fx_cover_mode=mv（全屏纯 MV 画面/隐藏全屏封面）", "fx_bg_mode=mv（全屏舞台背景纯 MV 画面）",
             "bg_mode=mv（首页网页背景显示 MV 视频）", "mv_window=true（打开首页 MV 视频小窗）"],
     "avoid": ["lyric_layout=mv 只是 KTV 双行歌词版式，不是 MV 画面", "不要用 lyric_switch / ui_zoom 冒充 MV 画面"]},
    {"topic": "透明度/玻璃/磨砂", "match": ("透明", "不透明", "玻璃", "磨砂", "毛玻璃", "背景可见", "虚化", "模糊", "opacity"),
     "use": ["ui_panel_opacity（界面面板不透明度 0~100，首页+全屏同一开关，越低越透明；调低界面透明度只用它）",
             "ui_opacity（仅首页界面文字透明度 0.5~1）", "lyric_opacity（歌词不透明度 10~100）",
             "bgfx_alpha（舞台背景律动透明度 10~100）", "bg_blur（背景毛玻璃模糊 0~60）"],
     "avoid": ["ui_zoom 是界面缩放、不是透明度", "改透明度不要动 lyric_layout / 歌词版式"]},
)


def _matched_keyword_routes(q):
    out = []
    ql = str(q or "").lower()
    if not ql:
        return out
    for rt in SETTING_KEYWORD_ROUTES:
        if any(str(k).lower() in ql for k in rt["match"]):
            out.append({"topic": rt["topic"], "use": list(rt["use"]), "avoid": list(rt["avoid"])})
    return out


def settings_catalog(query="", group=""):
    q = _clip(query or "", 60).lower()
    g = _clip(group or "", 20)
    cat = _catalog_with_current()
    group_note = ""
    if g and not any(g.lower() in e["group"].lower() for e in cat):
        g = ""  # 模型臆造的分组名（如 audio/界面）→ 忽略分组过滤，避免查空
        group_note = "group 未匹配任何分组（可选：外观/主题|歌词|舞台/律动|特效/弹幕|播放/音量|偏好（持久化）|AI 能力），已忽略分组过滤"
    hits = []
    for e in cat:
        if g and g.lower() not in e["group"].lower():
            continue
        if q:
            hay = " ".join([e["id"], e["zh"], e["group"], " ".join(e["aliases"]), e.get("pref_key") or "", e.get("note") or ""]).lower()
            qs = [t for t in re.split(r"[\s,，。.!！?？、]+", q) if t]
            if not any(t in hay for t in qs) and q not in hay:
                continue
        hits.append(e)
    # 打分排序：id/zh/别名 精确 > 包含
    def _rank(e):
        best = 0
        if q:
            if q == e["id"] or q == e["zh"]:
                best = 100
            elif any(q == a.lower() for a in e["aliases"]):
                best = 90
            elif q in e["id"] or q in e["zh"]:
                best = 70
            elif any(q in a.lower() for a in e["aliases"]):
                best = 60
            else:
                best = 20
        return (-best, e["id"])
    hits.sort(key=_rank)
    res = {"ok": True, "version": VERSION, "query": q, "group": g, "count": len(hits), "total": len(cat),
           "items": [_public_setting(e) for e in hits],
           "groups": sorted(set(e["group"] for e in cat)),
           "keyword_routes": _matched_keyword_routes(q),
           "note": "深层设置目录（只读当前值来自 ui_prefs.json）；改值用 ui_apply_setting(id, value)；标 apply_via=mcp_tool 的仅能由对应 MCP 工具/AI 能力面板改。MV 画面→mv_scene / fx_cover_mode / fx_bg_mode / bg_mode / mv_window；界面透明度（首页+全屏）→ui_panel_opacity。"}
    if group_note:
        res["group_note"] = group_note
    return res


def _resolve_setting(ref):
    r = _clip(ref or "", 60)
    if not r:
        return None, "missing_setting_id"
    cat = _catalog_with_current()
    for e in cat:
        if e["id"] == r:
            return e, None
    low = r.lower()
    for e in cat:
        if e["zh"] == r or low == e["id"]:
            return e, None
        if any(low == a.lower() for a in e["aliases"]):
            return e, None
    subs = [e for e in cat if r in e["zh"] or low in e["id"] or any(r in a for a in e["aliases"])]
    if len(subs) == 1:
        return subs[0], None
    if subs:
        return None, "ambiguous_setting: %s" % "/".join(e["id"] for e in subs[:6])
    # 令牌兜底（本地小模型常把 id 写成描述性英文：lyric_stroke_width → lyric_stroke / blur_level → bg_blur）
    toks = set(t for t in re.split(r"[^a-z0-9]+", low) if t)
    if toks:
        best, best_sc, tie = None, 0.0, False
        for e in cat:
            et = set(t for t in re.split(r"[^a-z0-9]+", e["id"].lower()) if t)
            for a in e["aliases"]:
                for t in re.split(r"[^a-z0-9]+", str(a).lower()):
                    if t:
                        et.add(t)
            sc = len(toks & et) / float(len(toks))
            if sc > best_sc:
                best, best_sc, tie = e, sc, False
            elif sc == best_sc and sc > 0:
                tie = True
        if best is not None and best_sc >= 0.6 and not tie:
            return best, None
    return None, "unknown_setting"


def _coerce_value(e, value):
    vt = e["value_type"]
    vals = e.get("values")
    if vt == "bool":
        b = _as_bool(value)
        if b is None:
            return None, "invalid_value: %s 需为 true/false" % e["id"]
        return b, None
    if vt == "enum":
        raw = str(value if value is not None else "").strip()
        s = raw.lower()
        if isinstance(vals, list):
            allowed = [str(x).lower() for x in vals]
            if s not in allowed:
                syn = ENUM_SYNONYMS.get(e["id"]) or {}
                canon = ""
                for k, names in syn.items():
                    if s == k.lower() or raw in names or s in [str(n).lower() for n in names]:
                        canon = k if k in allowed else ""
                        break
                if not canon:
                    for k in allowed:
                        if len(k) >= 3 and k in s:
                            canon = k
                            break
                if not canon:
                    return None, "invalid_value: %s 可选值 %s（收到「%s」）" % (e["id"], "/".join(allowed), _clip(raw, 20))
                s = canon
        return s, None
    if vt == "int":
        f = _num_arg(value, vals[0] if vals else None, vals[1] if vals else None)
        if f is None:
            return None, "invalid_value: %s 需为 %s~%s 的整数" % (e["id"], vals[0], vals[1])
        return int(round(f)), None
    if vt == "float":
        f = _num_arg(value, vals[0] if vals else None, vals[1] if vals else None)
        if f is None:
            return None, "invalid_value: %s 需为 %s~%s 的数字" % (e["id"], vals[0], vals[1])
        return round(f, 2), None
    return _clip(value, 60), None


_PREF_WRITER = None  # 测试钩子：callable(dict{key: str_value}) -> dict


def _norm_pref_value(k, v):
    """与 MCP set_ui_pref 同规则的偏好键值规范化（仅目录用到的键）。"""
    if k in ("bm_show_credit_lines", "bm_sid_auto_lyric", "bm_sid_auto_pf", "bm_ktv_lyric_on"):
        b = _as_bool(v)
        if b is None:
            return False, "", "需为 true/false"
        return True, ("true" if b else "false"), ""
    if k == "bm_tr_mode":
        s = str(v).strip().lower()
        if s not in ("stack", "replace", "side", "inline"):
            return False, "", "可选值：stack/replace/side/inline"
        return True, s, ""
    if k in ("bm_av_offset", "bm_ktv_offset"):
        lo, hi = (-5.0, 5.0) if k == "bm_av_offset" else (-10.0, 10.0)
        f = _num_arg(v, lo, hi)
        if f is None:
            return False, "", "需为数字（%s~%s）" % (lo, hi)
        return True, ("%.2f" % round(f, 2)).rstrip("0").rstrip("."), ""
    return False, "", "not_allowlisted"


def _write_prefs(pairs):
    if callable(_PREF_WRITER):
        return _PREF_WRITER(dict(pairs))
    try:
        import portable_pack  # type: ignore
        saved = portable_pack.save_ui_prefs(pairs, replace=False)
        return {"ok": True, "count": len(saved or {})}
    except Exception as e:
        return {"ok": False, "error": "prefs_write_unavailable: %s" % type(e).__name__,
                "hint": "未找到 portable_pack.save_ui_prefs（生产环境由 app.py 提供）；未写入任何偏好"}


def apply_setting(setting_id, value, wait_s=0.0):
    """按目录白名单修改一个深层设置项（ui 命令 或 白名单 ui_prefs 键）；未知项/非法值拒绝。"""
    e, err = _resolve_setting(setting_id)
    if err:
        cat = _catalog_with_current()
        return {"ok": False, "error": err, "executed": False,
                "suggestions": [{"id": x["id"], "zh": x["zh"]} for x in cat[:12]] if err == "unknown_setting" else []}
    if value is None or value == "":
        return {"ok": False, "error": "missing_value", "executed": False, "setting": {"id": e["id"], "zh": e["zh"]},
                "current": e.get("current"), "values": e.get("values"), "value_type": e["value_type"]}
    cv, err2 = _coerce_value(e, value)
    if err2:
        return {"ok": False, "error": err2, "executed": False, "setting": {"id": e["id"], "zh": e["zh"]},
                "values": e.get("values"), "value_type": e["value_type"], "current": e.get("current"),
                "hint": "取值需为 %s 类型%s；当前值 %s；可先 ui_search_setting 查范围" % (
                    e["value_type"], ("（" + "/".join(str(x) for x in e["values"]) + "）") if e.get("values") else "", e.get("current"))}
    base = {"version": VERSION, "setting": {"id": e["id"], "zh": e["zh"], "group": e["group"]},
            "value": cv, "apply_via": e["apply_via"], "previous": e.get("current")}
    if e["apply_via"] == "mcp_tool":
        base.update({"ok": False, "executed": False, "error": "use_mcp_tool", "mcp_tool": e.get("mcp_tool"),
                     "mcp_args": e.get("mcp_args"),
                     "hint": "该项由 AI 能力面板或 MCP 工具 %s 调整；本接口不代改（AI 选型/预算改动影响全局模型供给）" % e.get("mcp_tool")})
        return base
    if e["apply_via"] == "pref":
        okv, sv, er = _norm_pref_value(e["pref_key"], cv)
        if not okv:
            return {"ok": False, "error": "invalid_value: " + er, "executed": False, "setting": base["setting"]}
        w = _write_prefs({e["pref_key"]: sv})
        base.update({"ok": bool(w.get("ok")), "executed": bool(w.get("ok")), "saved": {e["pref_key"]: sv},
                     "persisted": bool(w.get("ok")), "mode": "pref"})
        if not w.get("ok"):
            base["error"] = w.get("error") or "prefs_write_failed"
            base["hint"] = w.get("hint") or ""
        else:
            base["note"] = "已写入 ui_prefs.json（%s=%s），下次加载/刷新生效" % (e["pref_key"], sv)
        return base
    # ui 命令（W54：e["command"] 可为单条 dict，也可为复合场景的「命令列表」）
    if isinstance(e["command"], list) and len(e["command"]) > 1:
        cmds = e["command"]
        if cv is not True:
            return {"ok": False, "error": "invalid_value: %s 是复合场景预设，只支持 value=true（应用整套场景）" % e["id"],
                    "executed": False, "setting": base["setting"], "values": [True]}
        total_wait = max(0.0, min(8.0, float(wait_s or 0)))
        results = []
        for idx, c in enumerate(cmds):
            cdict = c if isinstance(c, dict) else {}
            cargs = dict(cdict.get("args") or {})
            if cdict.get("value_key"):
                cargs[cdict.get("value_key") or "value"] = cv
            clean, cerr = _ui_clean(cdict.get("action") or "", cargs)
            if cerr:
                results.append({"action": cdict.get("action"), "args": cargs, "ok": False, "executed": False,
                                "queued": False, "error": "command_invalid: " + cerr})
                continue
            w = total_wait if idx == len(cmds) - 1 else 0.0
            r = dispatch_ui(cdict["action"], clean, wait_s=w)
            results.append({"action": cdict["action"], "args": clean, "ok": bool(r.get("ok")),
                            "executed": bool(r.get("executed")), "queued": bool(r.get("queued")),
                            "ui_id": r.get("ui_id"), "error": r.get("error") or "",
                            "result": r.get("result")})
        if total_wait > 0 and results:
            # 只有最后一步带 wait 唤醒前端；回查前面几步（之前仅入队）的真实回执
            _dl = time.time() + 1.5
            for x in results:
                if x.get("ok") and x.get("queued") and not x.get("executed") and x.get("ui_id") and time.time() < _dl:
                    _rr = ui_wait_result(x["ui_id"], max(0.05, _dl - time.time()))
                    if _rr.get("executed"):
                        x["executed"] = True
                        x["queued"] = False
                        x["ok"] = bool(_rr.get("ok"))
                        x["result"] = _rr.get("result")
                        if not x["ok"]:
                            x["error"] = _rr.get("error") or "frontend_command_failed"
        ok_n = sum(1 for x in results if x["ok"])
        ex_n = sum(1 for x in results if x["ok"] and x["executed"])
        q_n = sum(1 for x in results if x["ok"] and x["queued"] and not x["executed"])
        base.update({"ok": ok_n == len(cmds), "executed": ex_n == len(cmds), "queued": q_n > 0,
                     "ui_id": (results[-1].get("ui_id") if results else None),
                     "ui_ids": [x.get("ui_id") for x in results if x.get("ui_id")],
                     "commands": results, "results": results, "mode": "ui",
                     "applied_count": ok_n, "executed_count": ex_n, "queued_count": q_n, "total": len(cmds)})
        if not base["ok"]:
            _bad = [x for x in results if not x["ok"]]
            base["error"] = ((_bad[0].get("error") if _bad else "") or "ui_enqueue_failed")
            base["note"] = "复合场景 %d 项：%d 项入队成功、%d 项失败" % (len(cmds), ok_n, len(cmds) - ok_n)
        elif ex_n == len(cmds):
            base["note"] = "复合场景 %d 项：前端已执行 %d 项（已生效）" % (len(cmds), ex_n)
        else:
            base["note"] = "复合场景 %d 项已入队；已确认执行 %d 项，其余前端尚未回执（未确认生效）" % (len(cmds), ex_n)
        return base
    cmd = dict(e["command"] if not isinstance(e["command"], list) else e["command"][0])
    args = dict(cmd.get("args") or {})
    args[cmd.get("value_key") or "value"] = cv
    clean, cerr = _ui_clean(cmd["action"], args)
    if cerr:
        return {"ok": False, "error": "command_invalid: " + cerr, "executed": False, "setting": base["setting"],
                "command": {"action": cmd["action"], "args": args}, "values": e.get("values")}
    r = dispatch_ui(cmd["action"], clean, wait_s=max(0.0, min(8.0, float(wait_s or 0))))
    base.update({"ok": bool(r.get("ok")), "executed": bool(r.get("executed")), "queued": bool(r.get("queued")),
                 "ui_id": r.get("ui_id"), "command": {"action": cmd["action"], "args": clean},
                 "result": r.get("result"), "mode": "ui"})
    if not r.get("ok"):
        base["error"] = r.get("error") or "ui_enqueue_failed"
    else:
        base["note"] = ("前端已执行" if r.get("executed") else "已入队（前端轮询到后执行）")
    return base


# ===========================================================================
# 8. UI 指令桥分发（进程内调用 ui_bridge_api.handle_post/handle_get）
# ===========================================================================
_UI_DISPATCH = None  # 测试钩子：callable(action, args, wait_s) -> dict


def ui_frontend_online():
    """W54：只读判断前端 UI 指令桥心跳是否新鲜（在线才值得等回执）。"""
    try:
        import ui_bridge_api as _uib  # type: ignore
        st = _uib.handle_get("/api/ui/state", "")
        return bool(isinstance(st, dict) and st.get("fresh"))
    except Exception:
        return False


def ui_wait_result(ui_id, wait_s=2.0):
    """W54：dispatch_ui(wait_s=0) 入队后，轮询前端回写的 command_result 直到超时；返回同形 dict。
    用于「多步入队只等最后一步」后的补确认，以及把 queued 升级成 executed（绝不凭空当成功）。"""
    out = {"ok": False, "executed": False, "queued": True, "ui_id": ui_id, "status": "queued", "error": ""}
    if not ui_id:
        return out
    try:
        import ui_bridge_api as _uib  # type: ignore
    except Exception:
        return out
    try:
        wait = max(0.0, min(8.0, float(wait_s or 0)))
    except Exception:
        wait = 0.0
    deadline = time.time() + wait
    while True:
        rr = _uib.handle_get("/api/ui/result", "id=" + urllib.parse.quote(str(ui_id)))
        if isinstance(rr, dict) and rr.get("found") is True:
            out["executed"] = True
            out["queued"] = False
            out["ok"] = bool(rr.get("cmd_ok"))
            out["status"] = rr.get("status") or ("done" if out["ok"] else "failed")
            out["result"] = rr.get("result")
            out["error"] = "" if out["ok"] else str(rr.get("error") or "frontend_command_failed")
            return out
        if time.time() >= deadline:
            break
        time.sleep(0.06)
    return out


def dispatch_ui(action, args, wait_s=0.0):
    """入队 UI 指令并（可选）等待前端回写结果；语义与 MCP _ui_dispatch 一致。"""
    if callable(_UI_DISPATCH):
        return _UI_DISPATCH(action, args, wait_s)
    try:
        import ui_bridge_api as m  # type: ignore
    except Exception:
        return {"ok": False, "error": "ui_bridge_unavailable", "executed": False, "action": action,
                "hint": "未找到 ui_bridge_api 模块（需先合入 W50 UI 指令桥）"}
    r = m.handle_post("/api/ui/command", {"action": action, "args": args if isinstance(args, dict) else {},
                                          "source": "mood", "session": "mood"})
    if not isinstance(r, dict) or r.get("ok") is not True:
        return {"ok": False, "error": (r or {}).get("error") or "ui_enqueue_failed", "executed": False,
                "detail": (r or {}).get("detail") or "", "action": action}
    cid = r.get("id")
    out = {"ok": True, "action": action, "args": r.get("args") or args, "ui_id": cid, "queued": True,
           "executed": False, "frontend_online": bool(r.get("frontend_online")), "action_status": "queued"}
    try:
        wait = max(0.0, min(8.0, float(wait_s or 0)))
    except Exception:
        wait = 0.0
    deadline = time.time() + wait
    rr = {}
    while True:
        rr = m.handle_get("/api/ui/result", "id=" + urllib.parse.quote(str(cid or "")))
        if isinstance(rr, dict) and rr.get("found") is True:
            break
        if time.time() >= deadline:
            break
        time.sleep(0.08)
    if isinstance(rr, dict) and rr.get("found") is True:
        out["executed"] = True
        out["queued"] = False
        if p == "/api/mood/ping":
            lib = _load_library()
            hist = _load_history()
            return {"ok": True, "version": VERSION, "library_items": lib.get("total") or len(lib.get("items") or []),
                    "history_events": hist.get("total") or 0, "prefs_keys": len(_load_prefs()),
                    "write_scope": WRITABLE_PL_SCOPE, "readonly_error": READONLY_PL_ERROR,
                    "endpoints": ["/api/mood/ping", "/api/mood/facets", "/api/mood/search", "/api/mood/settings",
                                  "/api/mood/style/presets", "POST /api/mood/playlist", "POST /api/mood/style/apply",
                                  "POST /api/mood/settings/apply"]}
        out["status"] = "queued"
    return out


# ===========================================================================
# 9. HTTP 入口（app.py 路由补丁调用：handle_get(path, query_str) / handle_post(path, body)）
# ===========================================================================
def _as_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off"):
            return False
    return None


def _qs_get(query):
    q = urllib.parse.parse_qs(query or "")
    out = {}
    for k, v in q.items():
        if k in out:
            continue
        out[k] = v[0] if isinstance(v, list) and v else ""
    return out


def _opt_bool(v):
    if v is None or v == "":
        return None
    b = _as_bool(v)
    return b


def handle_get(path, query=""):
    p = str(path or "")
    qs = _qs_get(query if isinstance(query, str) else urllib.parse.urlencode(query or {}))
    try:
        if p == "/api/mood/ping":
            lib = _load_library()
            hist = _load_history()
            _mc = mood_catalog()
            return {"ok": True, "version": VERSION, "library_items": lib.get("total") or len(lib.get("items") or []),
                    "history_events": hist.get("total") or 0, "prefs_keys": len(_load_prefs()),
                    "moods": _mc["moods"], "mood_tags": _mc["tags"], "mood_defaults": _mc["defaults"],
                    "endpoints": ["/api/mood/ping", "/api/mood/facets", "/api/mood/search", "/api/mood/settings",
                                  "/api/mood/style/presets", "POST /api/mood/playlist", "POST /api/mood/style/apply",
                                  "POST /api/mood/settings/apply"]}
        if p == "/api/mood/facets":
            return library_facets(top=qs.get("top", 15))
        if p == "/api/mood/search":
            return search_songs(query=qs.get("query") or qs.get("q") or "", artist=qs.get("artist") or "",
                                tag=qs.get("tag") or qs.get("tags") or "", cover=qs.get("cover") or "any",
                                unplayed=_opt_bool(qs.get("unplayed")), min_duration=qs.get("min_duration"),
                                max_duration=qs.get("max_duration"), folder=qs.get("folder") or "",
                                limit=qs.get("limit", DEFAULT_LIMIT), sort=qs.get("sort") or "relevance",
                                non_music=(_opt_bool(qs.get("non_music")) is True))
        if p == "/api/mood/settings":
            return settings_catalog(query=qs.get("q") or qs.get("query") or "", group=qs.get("group") or "")
        if p == "/api/mood/style/presets":
            return style_presets()
        if p == "/api/mood/taste":
            return get_user_taste(top=qs.get("top", 8))
        if p == "/api/mood/playlists":
            _ls = read_local_playlists()
            return {"ok": True, "count": len(_ls), "path": _clip(_local_playlists_path(), 200),
                    "lists": [{"id": _p.get("id"), "name": _p.get("name"), "count": len(_p.get("tracks") or []),
                               "updatedAt": _p.get("updatedAt"), "mood": str(_p.get("id") or "").startswith("lp_mood_")} for _p in _ls[:30]],
                    "note": "本地歌单库 local_playlists.json（与播放器底栏「列表 → 本地歌单」同一份文件）"}
        if p == "/api/mood/playlist":
            # GET 保持只读：不联网、不写本地歌单库（B 站搜索/保存由工具层或 POST 显式开启）
            return create_mood_playlist(mood=qs.get("mood") or "", artist=qs.get("artist") or "",
                                        tags=qs.get("tags") or qs.get("tag") or "", ai_cover=_opt_bool(qs.get("ai_cover")),
                                        unplayed=_opt_bool(qs.get("unplayed")), limit=qs.get("limit"),
                                        apply=False, allow_apply=False,
                                        use_bili_search=False, taste=False, save_to_library=False)
    except Exception as e:
        return {"ok": False, "error": "mood_api_error: %s: %s" % (type(e).__name__, str(e)[:120])}
    return {"ok": False, "error": "unknown_mood_route", "path": _clip(p, 60)}


def handle_post(path, body):
    p = str(path or "")
    b = body if isinstance(body, dict) else {}
    try:
        if p == "/api/mood/search":
            return search_songs(query=b.get("query") or b.get("q") or "", artist=b.get("artist") or "",
                                tag=b.get("tag") or b.get("tags") or "", cover=b.get("cover") or "any",
                                unplayed=b.get("unplayed"), min_duration=b.get("min_duration"),
                                max_duration=b.get("max_duration"), folder=b.get("folder") or "",
                                limit=b.get("limit", DEFAULT_LIMIT), sort=b.get("sort") or "relevance",
                                non_music=(_opt_bool(b.get("non_music")) is True))
        if p == "/api/mood/playlist":
            try:
                ws = float(b.get("wait") or 0)
            except Exception:
                ws = 0.0
            return create_mood_playlist(mood=b.get("mood") or "", artist=b.get("artist") or "",
                                        tags=b.get("tags") or b.get("tag") or "", ai_cover=_opt_bool(b.get("ai_cover")),
                                        unplayed=_opt_bool(b.get("unplayed")), limit=b.get("limit"),
                                        apply=(b.get("apply") is True), allow_apply=(b.get("allow_apply") is True),
                                        wait_s=ws, online=(b.get("online") is True),
                                        include_non_music=(b.get("include_non_music") is True),
                                        use_bili_search=_post_flag(b, "use_bili_search", True),
                                        taste=_post_flag(b, "taste", True),
                                        save_to_library=_post_flag(b, "save_to_library", False),
                                        replace_queue=(b.get("replace_queue") is True),
                                        bili_max_queries=_to_int(b.get("bili_max_queries"), 3) or 3,
                                        mood_id=str(b.get("mood_id") or ""),
                                        auto_mood=_post_flag(b, "auto_mood", False),
                                        nonce=str(b.get("nonce") or "")[:64],
                                        exclude_keys=(b.get("exclude_keys") if isinstance(b.get("exclude_keys"), list) else None),
                                        fresh=_opt_bool(b.get("fresh")),
                                        exclude_favorites=_post_flag(b, "exclude_favorites", False),
                                        use_llm=_opt_bool(b.get("use_llm")))
        if p == "/api/mood/playlist/save":
            _name = _clip(b.get("name") or "情绪歌单", 80)
            _tr = b.get("tracks") if isinstance(b.get("tracks"), list) else None
            if _tr is None and isinstance(b.get("keys"), list):
                _tr = [{"key": _k} for _k in (b.get("keys") or [])]
            if _tr is None and isinstance(b.get("items"), list):
                _tr = b.get("items")
            _sr = save_playlist_to_library(name=_name, tracks=_tr or [], playlist_id=_clip(b.get("id") or "", 60), source="mood")
            if _sr.get("ok"):
                _sr["lists_count"] = len(read_local_playlists())
                _LAST_PLAYLIST.update({"id": _sr.get("id") or "", "name": _name, "ts": time.time()})
            return _sr
        if p == "/api/mood/style/apply":
            return style_mood(mood=b.get("mood") or "", apply=(b.get("apply") is not False),
                              wait_s=(float(b.get("wait") or 0) if isinstance(b.get("wait"), (int, float, str)) and str(b.get("wait") or "").replace(".", "", 1).isdigit() else 0.0),
                              preset=b.get("preset") or "")
        if p == "/api/mood/settings/apply":
            try:
                ws = float(b.get("wait") or 0)
            except Exception:
                ws = 0.0
            return apply_setting(b.get("id") or b.get("setting") or "", b.get("value"), wait_s=ws)
    except Exception as e:
        return {"ok": False, "error": "mood_api_error: %s: %s" % (type(e).__name__, str(e)[:120])}
    return {"ok": False, "error": "unknown_mood_route", "path": _clip(p, 60)}
