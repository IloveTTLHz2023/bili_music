# -*- coding: utf-8 -*-
"""W50 UI 指令桥后端模块（ui_bridge_api.py，纯标准库，独立可复制到 bili_music/ 生产目录）。

作用：把「MCP / 大模型 / 内置助手」发来的前端视觉与操作指令，经本模块入队；播放器页面（player.html 的
#bmUiBridgeJs 前端片段）用 GET /api/ui/commands 长轮询取走 → 调用既有前端 API/控件执行 → POST /api/ui/command_result
回写结果；同时前端用 POST /api/ui/state 周期心跳上报当前舞台/歌词/主题/特效/播放/面板状态，供 MCP 只读。

路由（由 app.py 的 2 处小补丁挂接，见 work/stage_mcp/patches.json）：
  POST /api/ui/command         body {action, args, source?, session?} → {ok, id, seq, queued, frontend_online}
  GET  /api/ui/commands        ?after=<seq>&wait=<ms 0..2500>&session= → {ok, commands[], cursor, latest, reset?}
  POST /api/ui/command_result  body {id, ok, result?, error?, elapsed_ms?} → {ok, recorded}
  POST /api/ui/state           body {前端 collectState()} → {ok, received}
  GET  /api/ui/state           → {ok, fresh, age_ms, state, pending, bridge_version}
  GET  /api/ui/result?id=uc-N  → {ok, found, known, status, cmd_ok, error, result}
  GET  /api/ui/commands/log?limit=20 → {ok, items, total}
  GET  /api/ui/ping            → {ok, bridge_version, pending, frontend_online}

安全：
  - 只允许 ACTION 白名单 + 参数白名单（validate_action / clean_action）；未知动作/非法参数直接拒绝，不入队。
  - 队列/结果/状态全部在内存（进程内），仅审计追加到 ui_commands.jsonl（可用环境变量 BM_UI_BRIDGE_AUDIT 覆盖路径；>2MB 自动轮转 .1）。
  - 不读写用户曲库/账号/歌词/偏好文件；前端收到动作只调既有公开 API 或既有 DOM 控件。
  - 队列上限 100 条、命令 TTL 180s、状态缓存 TTL 15s、长轮询上限 2500ms（app.py 为 ThreadingMixIn，长轮询不阻塞其它请求）。
  - 写权限闸门在 MCP 层（BM_MCP_ALLOW_WRITE=1 / --allow-write / confirm:true）+ app.py 路由只收本机回环/同源。
"""
import json
import os
import re
import threading
import time
import urllib.parse

BRIDGE_VERSION = "ui-bridge-1.2.0"
MAX_QUEUE = 100
MAX_RESULTS = 200
CMD_TTL_SEC = 180.0
STATE_TTL_SEC = 15.0
MAX_WAIT_MS = 2500
MAX_AUDIT_MEM = 300
MAX_AUDIT_BYTES = 2 * 1024 * 1024

PRESETS = ("auto", "mv_clean", "gmv_badge", "ktv_stage", "stagger_lr", "immersive_ring", "minimal_side")
STAGE_PRESETS = ("mv_clean", "gmv_badge", "ktv_stage", "stagger_lr", "immersive_ring", "minimal_side")
GENRES = ("duet", "ktv", "edm", "guofeng", "rap", "instrumental", "quiet", "longmix")
THEMES = ("nebula", "sakura", "ocean", "ember", "crimson", "mood")
LUMS = ("dark", "light")
LYRIC_LAYOUTS = ("mv", "lr", "fill")
LYRIC_SWITCHES = ("sweep", "fade", "pop", "glow", "none")
APPEAR_VALUES = {
    "cover_mode": ("plain", "vinyl", "cd", "pulse"),
    "fx_cover_mode": ("mv", "plain", "vinyl", "cd", "pulse"),
    "bg_mode": ("default", "mv", "fx", "lyric"),
    "fx_bg_mode": ("solid", "mv", "mvblur", "wallpaper"),
    "auto_hue": ("bool",),
    "lyric_fill_mode": ("accent", "theme", "custom", "invert"),
    "lyric_anim": ("fade", "none", "rise", "blur", "slide"),
    "bg_blur": ("range", 0, 60),
    "ui_trans_anim": ("bool",),
    "motion": ("auto", "on", "reduced", "off"),
    # W52：深层设置补齐（均映射前端既有控件；range 4 元组 = (lo, hi, step)）
    "auto_volume": ("bool",),                      # 自动音量（响度平衡）→ window.__bmAutoVol.setOn
    "lyric_stroke": ("range", 0, 20, 0.5),         # 歌词外描边粗细 px → #fltStroke
    "lyric_opacity": ("range", 10, 100, 5),        # 歌词不透明度 % → #fltOpacity
    "lyric_pos": ("range", 0, 85, 1),              # 歌词上下位置 → #fltPos
    "lyric_font": ("ktv", "hei", "kai", "li", "yuan", "song"),  # 歌词字体 → #selKtvFont
    "ui_zoom": ("range", 0.8, 1.3, 0.05),          # 界面缩放 → #rngUiZoom
    "ui_opacity": ("range", 0.5, 1, 0.05),         # 界面透明度 → #rngUiOpacity
    # W54：真实 MV 画面入口 + 首页/全屏共用的界面面板不透明度
    "mv_window": ("bool",),                        # 首页 MV 视频小窗（#btnMv → enterMv(false) / #mvWin，开/关）
    "ui_panel_opacity": ("range", 0, 100, 5),      # 界面面板不透明度 0~100（越低越透明；首页+全屏同一状态源 __bmW27UiFix.setVisibility(100-v) → __bmW1Alpha cardBg+lyrBg）
}
EFFECT_NAMES = ("beat_shake", "beat_auto", "ring", "bgfx", "danmaku", "danmaku_zone")
PLAY_ACTIONS = ("play", "pause", "toggle", "next", "prev", "seek", "volume", "mute", "shuffle", "repeat")
PANELS = ("settings", "stage_auto", "fx_control", "mixer", "monitor", "lyric_console", "look", "gen", "phontr")
STAGE_PARTS = ("ring", "bgfx", "cover", "lyric")
ACTION_NAMES = ("stage_set_layout", "stage_auto_set", "stage_genre_config", "lyric_style_set", "ui_set_theme",
                "ui_set_appearance", "effect_set", "play_control", "search_and_play", "ui_open_panel",
                "playlist_apply", "playlist_save", "playlist_open")  # W52 playlist_apply；W54 追加 playlist_save / playlist_open

_LOCK = threading.RLock()
_COND = threading.Condition(_LOCK)
_CMD = []
_SEQ = [0]
_RESULTS = {}
_STATE = [None]
_STATE_AT = [0.0]
_AUDIT = []
_AUDIT_FILE_OK = [True]


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------
def _short(v, n=120):
    s = "" if v is None else str(v)
    s = s.replace("\r", " ").replace("\n", " ").strip()
    return s[:n]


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


def _as_num(v, lo=None, hi=None):
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except Exception:
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    if lo is not None and f < lo:
        return None
    if hi is not None and f > hi:
        return None
    return f


def _tstr(ts=None):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts if ts is not None else time.time()))
    except Exception:
        return ""


def _audit_path():
    p = (os.environ.get("BM_UI_BRIDGE_AUDIT") or "").strip()
    if p:
        return p
    try:
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui_commands.jsonl")
    except Exception:
        return ""


def _audit_locked(row):
    """调用方需已持有 _LOCK。内存环形 + 追加 jsonl（失败不影响主流程）。"""
    try:
        _AUDIT.append(row)
        if len(_AUDIT) > MAX_AUDIT_MEM:
            _AUDIT[:] = _AUDIT[-MAX_AUDIT_MEM:]
    except Exception:
        pass
    p = _audit_path()
    if not p:
        return
    try:
        if os.path.exists(p) and os.path.getsize(p) > MAX_AUDIT_BYTES:
            bak = p + ".1"
            try:
                if os.path.exists(bak):
                    os.remove(bak)
                os.replace(p, bak)
            except Exception:
                pass
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        _AUDIT_FILE_OK[0] = False


# ---------------------------------------------------------------------------
# 参数白名单校验（MCP 层 mcp_server_bili._ui_validate 与这里同规则；返回 (clean, err)）
# err = (code, detail) 或 None
# ---------------------------------------------------------------------------
def _err(code, detail=""):
    return (str(code), detail)


def _clean_overrides(ov):
    if not isinstance(ov, dict):
        return None, _err("invalid_overrides", "overrides 需为 {genre: preset}")
    out = {}
    for k, v in list(ov.items())[:16]:
        ks = str(k).strip()
        if ks not in GENRES:
            return None, _err("unknown_genre", ks + " 不在 " + "/".join(GENRES))
        vs = str(v if v is not None else "").strip()
        if vs in ("", "auto", "reset", "default"):
            continue
        if vs not in STAGE_PRESETS:
            return None, _err("unknown_preset", vs + " 不在 " + "/".join(STAGE_PRESETS))
        out[ks] = vs
    return out, None


def _clean_tracks(raw):
    """W54：歌单曲目元数据白名单（未入库的在线 BV 播放前先由前端注册进 byKey）：[{key,bvid,aid,title,cover,upper,duration}]，最多 50 个。"""
    out, seen = [], set()
    if not isinstance(raw, list):
        return out

    def _i(v):
        try:
            return max(0, int(float(v or 0)))
        except Exception:
            return 0

    for t in raw[:60]:
        if not isinstance(t, dict):
            continue
        k = str(t.get("key") or t.get("bvid") or "").strip()
        if not k or k in seen or not re.match(r"^[0-9A-Za-z_#\-\.]{1,80}$", k):
            continue
        seen.add(k)
        out.append({
            "key": k, "bvid": _short(t.get("bvid") or k, 80), "aid": _i(t.get("aid")),
            "title": _short(t.get("title") or k, 200), "cover": _short(t.get("cover") or "", 500),
            "upper": _short(t.get("upper") or "", 100), "duration": _i(t.get("duration")),
        })
        if len(out) >= 50:
            break
    return out


def clean_action(action, args):
    """返回 (clean_args, err)"""
    a = args if isinstance(args, dict) else {}
    act = str(action or "").strip()
    if act == "stage_set_layout":
        preset = str(a.get("preset") or "").strip()
        if preset not in PRESETS:
            return None, _err("unknown_preset", "preset 需为 " + "/".join(PRESETS))
        return {"preset": preset}, None

    if act == "stage_auto_set":
        out = {}
        if "layout_auto" in a:
            b = _as_bool(a.get("layout_auto"))
            if b is None:
                return None, _err("invalid_value", "layout_auto 需为布尔")
            out["layout_auto"] = b
        if "intensity" in a and a.get("intensity") is not None:
            n = _as_num(a.get("intensity"), 0, 2)
            if n is None or int(n) != n:
                return None, _err("invalid_value", "intensity 需为 0/1/2")
            out["intensity"] = int(n)
        if "avoid" in a:
            b = _as_bool(a.get("avoid"))
            if b is None:
                return None, _err("invalid_value", "avoid 需为布尔")
            out["avoid"] = b
        if a.get("part_auto") is not None:
            pa = a.get("part_auto")
            if not isinstance(pa, dict):
                return None, _err("invalid_value", "part_auto 需为 {ring/bgfx/cover/lyric: bool}")
            po = {}
            for k, v in pa.items():
                ks = str(k).strip()
                if ks not in STAGE_PARTS:
                    return None, _err("invalid_value", "part_auto 仅支持 " + "/".join(STAGE_PARTS))
                b = _as_bool(v)
                if b is None:
                    return None, _err("invalid_value", "part_auto." + ks + " 需为布尔")
                po[ks] = b
            if po:
                out["part_auto"] = po
        if "genre_enabled" in a:
            b = _as_bool(a.get("genre_enabled"))
            if b is None:
                return None, _err("invalid_value", "genre_enabled 需为布尔")
            out["genre_enabled"] = b
        if "genre_allow_llm" in a:
            b = _as_bool(a.get("genre_allow_llm"))
            if b is None:
                return None, _err("invalid_value", "genre_allow_llm 需为布尔")
            out["genre_allow_llm"] = b
        if a.get("genre_overrides") is not None:
            ov, e = _clean_overrides(a.get("genre_overrides"))
            if e:
                return None, e
            out["genre_overrides"] = ov
        if not out:
            return None, _err("no_stage_args", "layout_auto/intensity/avoid/part_auto/genre_enabled/genre_allow_llm/genre_overrides 至少一项")
        return out, None

    if act == "stage_genre_config":
        out = {}
        if "enabled" in a:
            b = _as_bool(a.get("enabled"))
            if b is None:
                return None, _err("invalid_value", "enabled 需为布尔")
            out["enabled"] = b
        if "allow_llm" in a:
            b = _as_bool(a.get("allow_llm"))
            if b is None:
                return None, _err("invalid_value", "allow_llm 需为布尔")
            out["allow_llm"] = b
        if a.get("reset_overrides") is True:
            out["reset_overrides"] = True
        elif a.get("overrides") is not None:
            ov, e = _clean_overrides(a.get("overrides"))
            if e:
                return None, e
            out["overrides"] = ov
        if not out:
            return None, _err("no_genre_args", "enabled/allow_llm/overrides/reset_overrides 至少一项")
        return out, None

    if act == "lyric_style_set":
        out = {}
        if a.get("layout") not in (None, ""):
            v = str(a.get("layout")).strip()
            if v not in LYRIC_LAYOUTS:
                return None, _err("invalid_value", "layout 需为 " + "/".join(LYRIC_LAYOUTS))
            out["layout"] = v
        if a.get("switch") not in (None, ""):
            v = str(a.get("switch")).strip()
            if v not in LYRIC_SWITCHES:
                return None, _err("invalid_value", "switch 需为 " + "/".join(LYRIC_SWITCHES))
            out["switch"] = v
        for k in ("phonetic", "translate", "trad", "hidden"):
            if k in a and a.get(k) is not None:
                b = _as_bool(a.get(k))
                if b is None:
                    return None, _err("invalid_value", k + " 需为布尔")
                out[k] = b
        if a.get("font_scale") is not None:
            n = _as_num(a.get("font_scale"), 0.8, 1.8)
            if n is None:
                return None, _err("invalid_value", "font_scale 需为 0.8~1.8")
            out["font_scale"] = round(n, 1)
        if not out:
            return None, _err("no_lyric_args", "layout/switch/phonetic/translate/trad/font_scale/hidden 至少一项")
        return out, None

    if act == "ui_set_theme":
        out = {}
        if a.get("theme") not in (None, ""):
            v = str(a.get("theme")).strip().lower()
            if v not in THEMES:
                return None, _err("unknown_theme", "theme 需为 " + "/".join(THEMES))
            out["theme"] = v
        if a.get("lum") not in (None, ""):
            v = str(a.get("lum")).strip().lower()
            if v not in LUMS:
                return None, _err("unknown_lum", "lum 需为 dark/light")
            out["lum"] = v
        if not out:
            return None, _err("no_theme_args", "theme/lum 至少一项")
        return out, None

    if act == "ui_set_appearance":
        k = str(a.get("key") or "").strip()
        if k not in APPEAR_VALUES:
            return None, _err("unknown_appearance_key", "key 需为 " + "/".join(sorted(APPEAR_VALUES.keys())))
        spec = APPEAR_VALUES[k]
        v = a.get("value")
        if spec == ("bool",):
            b = _as_bool(v)
            if b is None:
                return None, _err("invalid_value", k + " 需为布尔")
            return {"key": k, "value": b}, None
        if spec[0] == "range":
            lo, hi = spec[1], spec[2]
            step = spec[3] if len(spec) >= 4 else 1
            n = _as_num(v, lo, hi)
            if n is None:
                return None, _err("invalid_value", "%s 需为 %s~%s 数字" % (k, lo, hi))
            n = round(round(n / step) * step, 4)
            if step >= 1:
                return {"key": k, "value": int(round(n))}, None
            return {"key": k, "value": n}, None
        sv = str(v).strip()
        if sv not in spec:
            return None, _err("invalid_value", k + " 可选值：" + "/".join(spec))
        return {"key": k, "value": sv}, None

    if act == "effect_set":
        name = str(a.get("name") or "").strip()
        if name not in EFFECT_NAMES:
            return None, _err("unknown_effect", "name 需为 " + "/".join(EFFECT_NAMES))
        out = {"name": name}
        if "on" in a and a.get("on") is not None:
            b = _as_bool(a.get("on"))
            if b is None:
                return None, _err("invalid_value", "on 需为布尔")
            out["on"] = b
        if a.get("value") is not None and a.get("value") != "":
            if name in ("beat_shake", "beat_auto"):
                n = _as_num(a.get("value"), 0, 1)
                if n is None:
                    return None, _err("invalid_value", "value（强度）需为 0~1")
                out["value"] = round(n, 3)
            elif name == "danmaku_zone":
                v = str(a.get("value")).strip()
                if v not in ("band", "stage", "off"):
                    return None, _err("invalid_value", "danmaku_zone 的 value 需为 band/stage/off")
                out["value"] = v
            elif name == "ring":
                v = str(a.get("value")).strip()
                if v != "auto" and v != "off" and not re.match(r"^[a-zA-Z0-9_]{1,32}$", v):
                    return None, _err("invalid_value", "ring 的 value 需为样式 id / off / auto")
                out["value"] = v
            elif name == "bgfx":
                v = str(a.get("value")).strip()
                if not re.match(r"^[a-zA-Z0-9_]{1,32}$", v):
                    return None, _err("invalid_value", "bgfx 的 value 需为样式 id")
                out["value"] = v
            else:
                return None, _err("invalid_value", name + " 不支持 value")
        if a.get("alpha") is not None:
            if name != "bgfx":
                return None, _err("invalid_value", "alpha 仅 bgfx 支持")
            n = _as_num(a.get("alpha"), 10, 100)
            if n is None:
                return None, _err("invalid_value", "alpha 需为 10~100")
            out["alpha"] = int(round(n))
        if a.get("scene") not in (None, ""):
            if name != "beat_shake":
                return None, _err("invalid_value", "scene 仅 beat_shake 支持")
            v = str(a.get("scene")).strip()
            if v not in ("home", "fs"):
                return None, _err("invalid_value", "scene 需为 home/fs")
            out["scene"] = v
        if name in ("beat_auto", "danmaku", "bgfx") and "on" not in out:
            return None, _err("missing_on", name + " 需提供 on（布尔）")
        if name == "danmaku_zone" and "value" not in out:
            return None, _err("missing_value", "danmaku_zone 需提供 value（band/stage/off）")
        return out, None

    if act == "play_control":
        ac = str(a.get("action") or "").strip()
        if ac not in PLAY_ACTIONS:
            return None, _err("unknown_play_action", "action 需为 " + "/".join(PLAY_ACTIONS))
        out = {"action": ac}
        v = a.get("value")
        if ac == "seek":
            n = _as_num(v, 0, 86400)
            if n is None:
                return None, _err("invalid_value", "seek 的 value 需为秒数（>=0）")
            out["value"] = n
        elif ac == "volume":
            n = _as_num(v, 0, 1)
            if n is None:
                return None, _err("invalid_value", "volume 的 value 需为 0~1")
            out["value"] = round(n, 3)
        elif ac in ("mute", "shuffle"):
            if v is not None:
                b = _as_bool(v)
                if b is None:
                    return None, _err("invalid_value", ac + " 的 value 需为布尔（可省略=切换）")
                out["value"] = b
        elif ac == "repeat":
            if v not in (None, ""):
                sv = str(v).strip()
                if sv not in ("all", "one", "off"):
                    return None, _err("invalid_value", "repeat 的 value 需为 all/one/off（可省略=循环切换）")
                out["value"] = sv
        return out, None

    if act == "search_and_play":
        q = _short(a.get("query") or "", 100)
        k = _short(a.get("key") or "", 80)
        if k and not re.match(r"^[0-9A-Za-z_#\-\.]{1,80}$", k):
            return None, _err("invalid_key", "key 含非法字符")
        if not q and not k:
            return None, _err("missing_query_or_key", "query / key 至少给一个")
        out = {}
        if q:
            out["query"] = q
        if k:
            out["key"] = k
        return out, None

    if act == "playlist_apply":
        # W52：把歌单（曲目 key 列表）写入播放队列并从第 1 首播放；W54：可带 tracks（在线/本地曲目元数据，前端先注册再替换）、append 追加、start 起始序号
        raw = a.get("keys")
        tracks = _clean_tracks(a.get("tracks"))
        if not isinstance(raw, list) and not tracks:
            return None, _err("missing_keys", "keys 需为非空曲目 key 数组（最多 50 个，来自曲库 library.json 或 B 站搜索结果）")
        keys = []
        for k in (raw if isinstance(raw, list) else [])[:50]:
            if isinstance(k, (dict, list)) or k is None:
                return None, _err("invalid_key", "keys 元素需为曲目 key 字符串（如 BV1xxxx）")
            ks = str(k).strip()
            if not re.match(r"^[0-9A-Za-z_#\-\.]{1,80}$", ks):
                return None, _err("invalid_key", "keys 含非法字符（仅允许字母/数字/_/#/-/.，长度 1~80）")
            if ks not in keys:
                keys.append(ks)
        if not keys and tracks:
            keys = [t["key"] for t in tracks][:50]
        if not keys:
            return None, _err("missing_keys", "keys 需为非空曲目 key 数组")
        out = {"keys": keys}
        nm = _short(a.get("name") or "", 40)
        if nm:
            out["name"] = nm
        if tracks:
            by = {t["key"]: t for t in tracks}
            seq = [by[k] for k in keys if k in by]
            if seq:
                out["tracks"] = seq[:50]
        if a.get("append") is True:
            out["append"] = True
        if a.get("start") not in (None, ""):
            n = _as_num(a.get("start"), 0, 49)
            if n is None:
                return None, _err("invalid_value", "start 需为 0~49 的整数")
            out["start"] = int(n)
        return out, None

    if act == "playlist_save":
        # W54：保存歌单到本地歌单库（前端 createLocalPlaylist → local_playlists.json，并打开底栏「列表 → 本地歌单」定位）
        tracks = _clean_tracks(a.get("tracks"))
        raw = a.get("keys")
        keys = []
        if isinstance(raw, list):
            for k in raw[:50]:
                if isinstance(k, (dict, list)) or k is None:
                    return None, _err("invalid_key", "keys 元素需为曲目 key 字符串")
                ks = str(k).strip()
                if not re.match(r"^[0-9A-Za-z_#\-\.]{1,80}$", ks):
                    return None, _err("invalid_key", "keys 含非法字符（仅允许字母/数字/_/#/-/.，长度 1~80）")
                if ks not in keys:
                    keys.append(ks)
        if not keys and not tracks:
            return None, _err("missing_keys", "keys 或 tracks 至少给一个（最多 50 首）")
        nm = _short(a.get("name") or "", 60) or "情绪歌单"
        if not str(nm).strip().startswith("情绪歌单"):
            # W60 写权限白名单：AI / MCP 只能保存到「情绪歌单」，用户自建歌单与收藏夹只读
            return None, _err("readonly_local_playlist",
                              "AI/MCP 只能把歌单保存到「情绪歌单」（名称需以「情绪歌单」开头）；"
                              "你自己的收藏夹与自建本地歌单对 AI 只读，不能经指令桥增删改。")
        out = {"name": nm}
        if keys:
            out["keys"] = keys[:50]
        if tracks:
            out["tracks"] = tracks[:50]
        return out, None

    if act == "playlist_open":
        # W54：打开底栏「列表」面板并定位标签：tab=local 本地歌单（可带 id 选中某个歌单）/ queue 当前队列
        tab = str(a.get("tab") or "local").strip().lower()
        if tab not in ("local", "queue"):
            return None, _err("invalid_value", "tab 需为 local | queue")
        out = {"tab": tab}
        pid = _short(a.get("id") or "", 60)
        if pid:
            if not re.match(r"^[0-9A-Za-z_\-]{1,60}$", pid):
                return None, _err("invalid_key", "id 含非法字符（仅允许字母/数字/_/-）")
            out["id"] = pid
        return out, None

    if act == "ui_open_panel":
        panel = str(a.get("panel") or "").strip()
        if panel not in PANELS:
            return None, _err("unknown_panel", "panel 需为 " + "/".join(PANELS))
        out = {"panel": panel}
        if "open" in a and a.get("open") is not None:
            b = _as_bool(a.get("open"))
            if b is None:
                return None, _err("invalid_value", "open 需为布尔")
            out["open"] = b
        if panel == "monitor" and out.get("open") is False:
            return None, _err("panel_close_not_supported", "monitor 面板仅支持打开")
        if a.get("group") not in (None, ""):
            if panel != "settings":
                return None, _err("invalid_value", "group 仅 settings 面板支持")
            out["group"] = _short(a.get("group"), 24)
        return out, None

    return None, _err("unknown_action", "action 不在白名单（/api/ui/command 不接受未知动作）")


# ---------------------------------------------------------------------------
# 队列/状态内部
# ---------------------------------------------------------------------------
def _front_online_locked(now=None):
    now = now if now is not None else time.time()
    return bool(_STATE[0] is not None and (now - _STATE_AT[0]) < STATE_TTL_SEC)


def _prune_locked(now):
    keep = []
    expired = 0
    for c in _CMD:
        if c.get("status") == "queued" and (now - float(c.get("ts") or 0)) > CMD_TTL_SEC:
            c["status"] = "expired"
            c["error"] = "expired_no_frontend"
            expired += 1
            if expired <= 5:
                _audit_locked({"ev": "expire", "id": c.get("id"), "action": c.get("action"), "at": _tstr(now), "ts": round(now, 3)})
        keep.append(c)
    if len(keep) > MAX_QUEUE * 2:
        # 只保留未过期 + 最近的
        queued = [c for c in keep if c.get("status") == "queued"]
        done = [c for c in keep if c.get("status") != "queued"][-(MAX_QUEUE * 2 - min(len(queued), MAX_QUEUE)):]
        keep = done + queued
    _CMD[:] = keep
    if len(_RESULTS) > MAX_RESULTS:
        for k in list(_RESULTS.keys())[:len(_RESULTS) - MAX_RESULTS]:
            _RESULTS.pop(k, None)


def _sanitize_state(body):
    """裁剪前端心跳状态为 ≤ 24KB 的安全子集（仅白名单键）。"""
    if not isinstance(body, dict):
        return None
    keep_keys = ("ts", "page", "playing", "paused", "pos", "duration", "volume", "muted", "cur_key", "title", "upper",
                 "stage", "lyric", "ui", "effects", "panels", "bridge")
    out = {}
    for k in keep_keys:
        if k in body:
            out[k] = body[k]
    try:
        raw = json.dumps(out, ensure_ascii=False)
    except Exception:
        return None
    if len(raw) > 24000:
        for k in ("stage",):
            if k in out and isinstance(out[k], dict):
                out[k] = {kk: out[k][kk] for kk in ("ready", "preset", "presetLabel", "mode", "w21Profile", "auto", "layoutAuto", "avoidOn", "intensity", "manualPreset", "decision") if kk in out[k]}
        try:
            raw = json.dumps(out, ensure_ascii=False)
        except Exception:
            return None
        if len(raw) > 24000:
            return None
    # 规范化：重新解析确保只含 JSON 基本类型
    try:
        return json.loads(raw)
    except Exception:
        return None


def _cmd_accept(body):
    action = str((body or {}).get("action") or "").strip()
    if action not in ACTION_NAMES:
        return {"ok": False, "error": "unknown_action", "detail": _short(action, 60), "allowed": list(ACTION_NAMES)}
    args = (body or {}).get("args") if isinstance((body or {}).get("args"), dict) else {}
    clean, err = clean_action(action, args)
    if err:
        return {"ok": False, "error": err[0], "detail": err[1], "action": action}
    source = _short((body or {}).get("source") or "unknown", 24)
    session = _short((body or {}).get("session") or "", 40)
    now = time.time()
    with _COND:
        _prune_locked(now)
        _SEQ[0] += 1
        seq = _SEQ[0]
        cid = "uc-%d" % seq
        row = {"id": cid, "seq": seq, "action": action, "args": clean, "source": source, "session": session,
               "ts": round(now, 3), "created_at": _tstr(now), "status": "queued"}
        _CMD.append(row)
        online = _front_online_locked(now)
        _audit_locked({"ev": "command", "id": cid, "seq": seq, "action": action, "args": clean, "source": source,
                       "session": session, "ts": round(now, 3), "at": _tstr(now), "frontend_online": online})
        _COND.notify_all()
    return {"ok": True, "id": cid, "seq": seq, "action": action, "args": clean, "queued": True,
            "frontend_online": bool(online), "bridge_version": BRIDGE_VERSION,
            "note": "已入队；前端页面轮询到后执行并回写 /api/ui/command_result（未打开前端时保留 %ds 后过期）" % int(CMD_TTL_SEC)}


def _cmds_get(query):
    q = urllib.parse.parse_qs(query or "")
    try:
        after = max(0, int((q.get("after") or ["0"])[0] or 0))
    except Exception:
        after = 0
    try:
        wait_ms = max(0, min(MAX_WAIT_MS, int((q.get("wait") or ["0"])[0] or 0)))
    except Exception:
        wait_ms = 0
    deadline = time.time() + wait_ms / 1000.0
    with _COND:
        while True:
            now = time.time()
            _prune_locked(now)
            latest = _SEQ[0]
            if after > latest:
                return {"ok": True, "commands": [], "cursor": latest, "latest": latest, "reset": True,
                        "frontend_online": _front_online_locked(now), "server_time": round(now, 3),
                        "note": "after 大于服务端最新 seq（后端可能重启过）→ 光标已重置为 latest"}
            cmds = [dict(c) for c in _CMD if c["seq"] > after and c["status"] == "queued"]
            if cmds:
                picked = cmds[:20]
                return {"ok": True, "commands": picked, "cursor": picked[-1]["seq"], "latest": latest,
                        "frontend_online": _front_online_locked(now), "server_time": round(now, 3)}
            rem = deadline - time.time()
            if rem <= 0:
                return {"ok": True, "commands": [], "cursor": after, "latest": latest, "wait_ms": wait_ms,
                        "frontend_online": _front_online_locked(now), "server_time": round(now, 3)}
            _COND.wait(min(rem, 0.5))


def _result_record(body):
    body = body if isinstance(body, dict) else {}
    cid = _short(body.get("id") or "", 24)
    if not re.match(r"^uc-\d{1,12}$", cid):
        return {"ok": False, "error": "invalid_id", "detail": "id 需形如 uc-12"}
    ok = _as_bool(body.get("ok")) is True
    err = _short(body.get("error") or "", 160)
    res = body.get("result")
    try:
        if res is not None:
            rj = json.dumps(res, ensure_ascii=False)
            if len(rj) > 4000:
                res = {"truncated": True, "preview": rj[:2000]}
            else:
                res = json.loads(rj)
    except Exception:
        res = None
    elapsed = _as_num(body.get("elapsed_ms"), 0, 600000)
    elapsed = int(round(elapsed)) if elapsed is not None else None
    now = time.time()
    with _COND:
        found = False
        act = ""
        for c in _CMD:
            if c.get("id") == cid:
                act = c.get("action") or ""
                c["status"] = "done" if ok else "failed"
                c["ok"] = ok
                c["error"] = err
                c["result_at"] = round(now, 3)
                c["elapsed_ms"] = elapsed
                found = True
                break
        _RESULTS[cid] = {"ok": ok, "error": err, "result": res, "elapsed_ms": elapsed, "at": round(now, 3), "ts": now, "action": act}
        _audit_locked({"ev": "result", "id": cid, "action": act, "ok": ok, "error": err, "elapsed_ms": elapsed, "result": res,
                       "at": _tstr(now), "ts": round(now, 3)})
        _prune_locked(now)
        _COND.notify_all()
    return {"ok": True, "id": cid, "recorded": True, "found_command": found, "status": ("done" if ok else "failed")}


def _state_store(body):
    st = _sanitize_state(body)
    if st is None:
        return {"ok": False, "error": "invalid_state", "detail": "state 需为 JSON 对象且 ≤24KB"}
    now = time.time()
    with _LOCK:
        _STATE[0] = st
        _STATE_AT[0] = now
    return {"ok": True, "received": True, "server_time": round(now, 3), "bridge_version": BRIDGE_VERSION}


def _state_get():
    now = time.time()
    with _LOCK:
        _prune_locked(now)
        stt = _STATE[0]
        at = _STATE_AT[0]
        fresh = bool(stt is not None and (now - at) < STATE_TTL_SEC)
        pending = sum(1 for c in _CMD if c.get("status") == "queued")
        out = {"ok": True, "bridge_version": BRIDGE_VERSION, "fresh": fresh,
               "age_ms": (int(round((now - at) * 1000)) if stt is not None else None),
               "state_at": (_tstr(at) if stt is not None else ""), "pending": pending,
               "state_ttl_sec": STATE_TTL_SEC, "state": stt, "server_time": round(now, 3)}
        if stt is None:
            out["note"] = "前端尚未上报状态：确认播放器页面已打开且已合入 #bmUiBridgeJs 片段"
        elif not fresh:
            out["note"] = "前端心跳已过期（>%ds）：页面可能已关闭/隐藏；state 为最后一次上报快照" % int(STATE_TTL_SEC)
        return out


def _result_get(query):
    q = urllib.parse.parse_qs(query or "")
    cid = _short((q.get("id") or [""])[0] or "", 24)
    if not re.match(r"^uc-\d{1,12}$", cid):
        return {"ok": False, "error": "invalid_id"}
    with _LOCK:
        _prune_locked(time.time())
        res = _RESULTS.get(cid)
        cmd = None
        for c in _CMD:
            if c.get("id") == cid:
                cmd = c
                break
        if res is not None:
            return {"ok": True, "found": True, "known": True, "id": cid, "status": (cmd.get("status") if cmd else ("done" if res.get("ok") else "failed")),
                    "cmd_ok": bool(res.get("ok")), "error": res.get("error") or "", "result": res.get("result"),
                    "elapsed_ms": res.get("elapsed_ms"), "at": res.get("at"), "action": (cmd.get("action") if cmd else "")}
        return {"ok": True, "found": False, "known": bool(cmd), "id": cid,
                "status": (cmd.get("status") if cmd else "unknown"), "action": (cmd.get("action") if cmd else "")}


def _log_get(query):
    q = urllib.parse.parse_qs(query or "")
    try:
        limit = max(1, min(50, int((q.get("limit") or ["20"])[0] or 20)))
    except Exception:
        limit = 20
    with _LOCK:
        items = list(_AUDIT[-limit:])
        total = len(_AUDIT)
    return {"ok": True, "items": items, "total": total, "audit_file_ok": bool(_AUDIT_FILE_OK[0]),
            "bridge_version": BRIDGE_VERSION, "server_time": round(time.time(), 3)}


# ---------------------------------------------------------------------------
# app.py 路由入口（与 app.py 补丁约定：handle_get(path, query_str) / handle_post(path, body)）
# ---------------------------------------------------------------------------
def handle_get(path, query=""):
    p = str(path or "")
    if p == "/api/ui/commands":
        return _cmds_get(query if isinstance(query, str) else urllib.parse.urlencode(query or {}))
    if p == "/api/ui/state":
        return _state_get()
    if p == "/api/ui/result":
        return _result_get(query if isinstance(query, str) else urllib.parse.urlencode(query or {}))
    if p == "/api/ui/commands/log":
        return _log_get(query if isinstance(query, str) else urllib.parse.urlencode(query or {}))
    if p == "/api/ui/ping":
        st = _state_get()
        return {"ok": True, "bridge_version": BRIDGE_VERSION, "pending": st.get("pending"), "frontend_online": bool(st.get("fresh")),
                "server_time": round(time.time(), 3), "actions": list(ACTION_NAMES)}
    return {"ok": False, "error": "unknown_ui_route", "path": _short(p, 60)}


def handle_post(path, body):
    p = str(path or "")
    b = body if isinstance(body, dict) else {}
    if p == "/api/ui/command":
        return _cmd_accept(b)
    if p == "/api/ui/command_result":
        return _result_record(b)
    if p == "/api/ui/state":
        return _state_store(b)
    return {"ok": False, "error": "unknown_ui_route", "path": _short(p, 60)}


def reset_for_tests():
    """仅测试用：清空内存队列/结果/状态/审计（不删文件）。"""
    with _COND:
        _CMD[:] = []
        _RESULTS.clear()
        _SEQ[0] = 0
        _STATE[0] = None
        _STATE_AT[0] = 0.0
        _AUDIT[:] = []
        _AUDIT_FILE_OK[0] = True
        _COND.notify_all()
    return True


def snapshot():
    with _LOCK:
        return {"bridge_version": BRIDGE_VERSION, "queue_len": len(_CMD), "pending": sum(1 for c in _CMD if c.get("status") == "queued"),
                "seq": _SEQ[0], "results": len(_RESULTS), "frontend_online": _front_online_locked(),
                "state_fresh": bool(_STATE[0] is not None and (time.time() - _STATE_AT[0]) < STATE_TTL_SEC),
                "audit_mem": len(_AUDIT), "audit_file_ok": bool(_AUDIT_FILE_OK[0])}
