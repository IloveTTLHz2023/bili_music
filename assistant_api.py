# -*- coding: utf-8 -*-
"""assistant_api.py —— 监控台 AI 助手后端（自然语言对话 + 工具执行，W47）。

定位
----
挂在生产 ``app.py`` 的 ``/api/assistant/*`` 路由之上（路由补丁见 patches.json）：

- ``POST /api/assistant/chat``   ：用户自然语言 → 复用 ``llm_lyric_bridge`` 的模型供给
  （本地 llama-server / 在线 DeepSeek / Ling / Pollinations）→ 解析为
  ``{"reply": str, "actions": [{"tool": str, "args": dict}]}`` → 按白名单/权限校验后执行 →
  回传回复 + 每条动作的状态/结果/前端 ui_action + 用量与耗时。
- ``GET  /api/assistant/tools``  ：工具清单（只读 / 操作 / 是否需「允许 AI 接管操作」）。
- ``GET  /api/assistant/providers``：模型供给可用状态（复用 bridge.providers_status，不含 Key）。
- ``GET  /api/assistant/audit``  ：最近审计记录（内存 + assistant_audit.jsonl 追加写）。
- ``POST /api/assistant/action`` ：不经过模型直接执行/上报一个工具动作（快捷按钮 & 前端执行回报）。
- ``POST /api/assistant/ui_event`` / ``GET /api/assistant/ui_events``（W50）：监控台全量行为记录（USER/AI/TOOL/SYS/FX）追加写
  ``ui_events.jsonl`` 与最近 N 条回读（脱敏、截断；不写用户数据）。

安全边界（铁律）
----------------
1. 只读工具（get_now_playing / get_recent_logs / get_lyric_status / search_lyric_web）随时可执行：
   只读 ``library.json`` 白名单字段、``lyrics/*.json``、``moni_log.query_logs``、本地候选缓存；
   输出统一脱敏（cookie / SESSDATA / bili_jct / Bearer / sk- / token / api_key 等一律替换），
   日志 detail 截断 180 字、最多 50 条。
2. 操作工具（regenerate_lyric / reformat_lyric / proofread_lyric）**默认拒绝**：仅当请求体
   ``allow_control is True``（前端开关「允许 AI 接管操作」）才放行；否则返回
   ``status=denied_need_allow_control / error=need_allow_control``，不改任何状态。
3. 模型输出的工具名必须是本模块 7 个工具之一；命中 ``assistant_console_mvp.FORBIDDEN_TOOL_NAMES``
   或未知名字一律 ``tool_not_allowlisted``；参数键命中 ``assistant_console_mvp.FORBIDDEN_PARAM_NAMES``
   （force/pipe/align/linewise/interrupt/replace/all/enforce_lru/undo）或未声明 → 拒绝。
4. 不写任何用户数据：不写 ``lyrics/``、``library.json``、``ui_prefs.json``、``player.html``；
   ``proofread_lyric`` 只出建议预览（``preview_only=True, written=False``）；
   ``regenerate_lyric`` / ``reformat_lyric`` 由后端校验后派发 ``ui_action`` 给前端，
   由前端点击既有 UI 入口（``#bmLc2Gen`` / ``#rngLyricScale`` / ``#fltAlign`` / 歌词显隐）生效。
5. 审计：内存环形 300 条 + 追加写 ``assistant_audit.jsonl``（``BM_ASSISTANT_AUDIT_PATH`` 可覆盖，
   仅记录消息前 60 字预览、工具名/参数键名/状态/用量，不落 Key / 完整歌词 / Cookie）。

版本：w49-assistant-api-2.0.0（2026-12-26；W49 监控台整合：本地模型选中/对话前按需自动加载 + providers 可加载提示）
  - ``POST /api/assistant/ensure_provider``：{provider:"local_xxx"} → 仅对白名单本地 provider（18101–18104 /
    18201–18204、managed、llama-server.exe 与模型文件均存在、自登记 PID）触发后台自动加载（复用
    ``ai_ability_api.ensure_local_llm_loaded``），立即返回 {starting:true}，前端轮询 /api/assistant/providers；
  - ``GET /api/assistant/providers``：本地模型除 available 外新增 can_load / load_state / load_note /
    port / model_file_exists / deploy_hint / downloadable / hint（只读探测，绝不启动进程）。
"""
from __future__ import annotations

import copy
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request

VERSION = "w56-assistant-api-2.5.0"  # W56：+多层 Skill 嵌套路由（L0→L1/L2，BM_W56_SKILLS 默认 0；task 声明交能力路由 adapter；场景工具子集 + 场景闸门）
_MOD_DIR = os.path.dirname(os.path.abspath(__file__))

try:
    import llm_lyric_bridge as bridge  # type: ignore
except Exception:  # pragma: no cover
    bridge = None
try:
    import assistant_console_mvp as mvp  # type: ignore
except Exception:  # pragma: no cover
    mvp = None
try:
    import skill_router as _skills  # type: ignore  # W56：多层 Skill 嵌套路由（L0→L1/L2）
except Exception:  # pragma: no cover
    _skills = None

MAX_MESSAGE_LEN = 2000
MAX_SESSION_LEN = 128
MAX_ACTIONS = 4
MAX_AUDIT = 300
AUDIT_PATH = os.environ.get("BM_ASSISTANT_AUDIT_PATH") or os.path.join(_MOD_DIR, "assistant_audit.jsonl")
# W50：行为事件（USER/AI/TOOL/SYS/FX）落盘路径（BM_ASSISTANT_UI_EVENTS_PATH 可覆盖，便于测试隔离）
UI_EVENT_PATH = os.environ.get("BM_ASSISTANT_UI_EVENTS_PATH") or os.path.join(_MOD_DIR, "ui_events.jsonl")


def _ensure_wait_default():
    """本地模型按需自动加载的最长等待（秒）；BM_ASSISTANT_ENSURE_WAIT_S 可覆盖，夹取 5–60。"""
    try:
        v = float(os.environ.get("BM_ASSISTANT_ENSURE_WAIT_S") or 25.0)
    except Exception:
        v = 25.0
    return max(5.0, min(60.0, v))


ENSURE_WAIT_S = _ensure_wait_default()
_ENSURE_LOCK = threading.Lock()
_ENSURE_STATE = {}   # pid -> {inflight, done, ok, reason, note, started_at, finished_at, wait_s}
_ENSURE_TRIED = {}   # pid -> [reason, note]（不做冷却；真实冷却由 ai_ability_api 负责）

# ---------------------------------------------------------------- 工具清单
TOOLS = (
    {
        "name": "get_now_playing", "level": "read", "executor": "backend", "need_allow_control": False,
        "arg_names": ("key",),
        "description": "读取当前正在播放的曲目信息（前端上下文 + library.json 只读元数据 + 歌词缓存概况）",
        "args": {"key": "可选；缺省用前端传来的当前播放 key"},
    },
    {
        "name": "get_recent_logs", "level": "read", "executor": "backend", "need_allow_control": False,
        "arg_names": ("limit", "kind", "kw"),
        "description": "读取最近 N 条运行日志（moni_log.query_logs，只读；默认不含函数调用噪声；已脱敏）",
        "args": {"limit": "1~50，默认 10", "kind": "逗号分隔：lyric/asr/songid/strip/play/op/sys/func/all", "kw": "关键词，可选"},
    },
    {
        "name": "get_lyric_status", "level": "read", "executor": "backend", "need_allow_control": False,
        "arg_names": ("key",),
        "description": "查看当前曲目本地歌词缓存状态（lyrics/<key>.json 是否存在 / 行数 / 首尾句 / 来源）",
        "args": {"key": "可选；缺省用当前播放 key"},
    },
    {
        "name": "search_lyric_web", "level": "read", "executor": "backend", "need_allow_control": False,
        "arg_names": ("kw", "q", "title", "key"),
        "description": "本地找词：按关键词在 library.json 曲库与本地歌词/候选缓存中检索（不联网抓取，标注 online=false）",
        "args": {"kw": "歌名 / 关键词", "key": "可选；直接查该 key 是否已有歌词缓存"},
    },
    {
        "name": "regenerate_lyric", "level": "action", "executor": "frontend", "need_allow_control": True,
        "arg_names": ("key",),
        "description": "重新生成歌词：派发前端 ui_action，调用自适应歌词引擎一键入口（/api/lyric/auto_policy/one_click，规则直通+按需模型+P0 锁保护），异常时回退 /api/lyric/task/refresh",
        "args": {"key": "可选；缺省用当前播放 key"},
    },
    {
        "name": "reformat_lyric", "level": "action", "executor": "frontend", "need_allow_control": True,
        "arg_names": ("font_scale", "show", "text_align", "key"),
        "description": "调整歌词版式：frontend ui_action 操作既有控件（#rngLyricScale 字号 0.8~1.8 / 歌词显隐 / #fltAlign 对齐）",
        "args": {"font_scale": "0.8~1.8（字号倍率）", "show": "true/false（歌词显隐）", "text_align": "center|left|right"},
    },
    {
        "name": "proofread_lyric", "level": "action", "executor": "backend", "need_allow_control": True,
        "arg_names": ("key", "max_lines"),
        "description": "校对当前歌词：调用大模型只做保守校对建议（去署名/广告/空行、错字/空格、重复行），只出预览不写缓存",
        "args": {"key": "可选；缺省用当前播放 key", "max_lines": "1~60，默认 40"},
    },
    # ---- W52 新增：情绪歌单 / 曲库检索 / 审美预设 / 深层设置（复用 mood_playlist_api.py）----
    {
        "name": "search_songs", "level": "read", "executor": "backend", "need_allow_control": False,
        "arg_names": ("query", "artist", "tag", "cover", "unplayed", "min_duration", "max_duration", "folder", "limit", "sort"),
        "description": "检索本地曲库（library.json + play_history.db 只读）：按关键词/歌手(如 阿梓)/标签(古风/戏腔/AI翻唱/电音/纯音乐…)/cover=ai|human/未听过/时长/文件夹筛选，返回 key/标题/UP/时长/是否听过/播放次数/派生标签/命中原因",
        "args": {"query": "关键词（歌名/描述）", "artist": "歌手/UP/别名（如 阿梓）", "tag": "逗号分隔标签：古风/戏腔/AI翻唱/翻唱/电音/DJ/纯音乐/二次元/说唱/摇滚/甜/emo/高燃/战歌/治愈/怀旧…",
                 "cover": "any | ai（仅 AI 翻唱）| human（排除 AI 翻唱）", "unplayed": "true=只要没听过的 / false=只要听过的",
                 "min_duration": "最短时长(秒)", "max_duration": "最长时长(秒)", "folder": "文件夹名关键词", "limit": "1~50 默认 10", "sort": "relevance|short|long|plays"},
    },
    {
        "name": "list_library_facets", "level": "read", "executor": "backend", "need_allow_control": False,
        "arg_names": ("top",),
        "description": "曲库统计画像：总数/已听未听；文件夹/UP/分区/派生标签 TOP；关键词命中（阿梓/AI翻唱/翻唱/古风/戏腔/电音/DJ/纯音乐/日语/二次元/高燃/emo/甜/说唱/摇滚/粤语/live/现场 各自 total/unplayed/played）；播放历史主题分布。用于确认本地有没有某歌手或类型",
        "args": {"top": "1~50，默认 15"},
    },
    {
        "name": "get_user_taste", "level": "read", "executor": "backend", "need_allow_control": False,
        "arg_names": ("top",),
        "description": "用户口味画像（只读本机文件，不联网）：播放足迹 play_history.db（播放次数/重播/常听时段/听歌主题 src）+ 本机点赞/投币/收藏行为 + 曲库派生标签 + 本地歌单 + 已同步的 B 站账号资料（profiles/<mid>/history.json、watchlater.json、interactions.json；未登录或未同步则如实 available=false + 原因）；返回偏好曲风/常听 UP/时长偏好/常听时段/喜欢的歌 + 可直接用于 B 站搜索的关键词 search_keywords",
        "args": {"top": "TOP 条数 3~20，默认 8"},
    },
    {
        "name": "search_bili", "level": "read", "executor": "backend", "need_allow_control": False,
        "arg_names": ("query", "limit", "min_duration", "max_duration", "music_only"),
        "description": "B 站搜索（在线只读，复用 search_online，不写曲库/歌单/账号）：按关键词搜视频，用 music_detect 过滤教程/非音乐/时长异常，返回 BV/标题/UP/时长/播放量/封面/是否音乐/是否已在本地曲库 + 过滤统计；网络/风控/无结果时如实返回 ok=false 与原因（不编造）",
        "args": {"query": "关键词（歌名/UP/曲风，如「高燃 战歌」「阿梓 AI翻唱」）", "limit": "1~30，默认 10",
                 "min_duration": "最短时长秒（可选，默认 20）", "max_duration": "最长时长秒（可选，默认 1800）",
                 "music_only": "默认 true：仅保留 music_detect 判定为 music/likely 的条目"},
    },
    {
        "name": "ui_search_setting", "level": "read", "executor": "backend", "need_allow_control": False,
        "arg_names": ("query", "group"),
        "description": "搜索「深层设置」目录：给中文说法（MV/画面/背景视频→mv_scene·fx_cover_mode·fx_bg_mode·bg_mode·mv_window；透明度/面板/玻璃/磨砂→ui_panel_opacity·ui_opacity·lyric_opacity·bgfx_alpha·bg_blur；以及自动音量/弹幕/律动/歌词描边/歌词字号/歌词版式/换句特效/自动舞台/封面形态/界面缩放/主题/署名行/翻译显示方式/音画偏移…）→ 返回 id、中文名、取值范围、当前值(ui_prefs 只读)、apply_via、对应命令与 keyword_routes（关键词→该用/不该用哪些 id）；改值用 ui_apply_setting（或命令里列的既有工具）",
        "args": {"query": "中文/键名关键词，如 自动音量 / 毛玻璃 / 弹幕 / 歌词描边 / 缩放；留空列全部", "group": "可选分组：外观/主题|歌词|舞台/律动|特效/弹幕|播放/音量|偏好（持久化）|AI 能力"},
    },
    {
        "name": "create_mood_playlist", "level": "read", "executor": "backend", "need_allow_control": False,
        "arg_names": ("mood", "artist", "tags", "ai_cover", "unplayed", "limit", "apply", "use_bili_search", "taste", "save_to_library", "replace_queue"),
        "description": "情绪/场景/喜好歌单（W54 增强）：给用户原话或结构化条件 → 解析歌手/标签/未听过/AI翻唱/情绪/数量 → 本地曲库检索打分 + 用户口味画像（播放习惯/点赞/收藏）+ 真的调用 B 站搜索（在线只读，失败降级仅本地）按约 4:1 融合 → 返回曲目（每条带 来源 local/bili、BV、UP、时长、封面、入选理由）+ 解读 + 漏斗 + summary_text + bili_search/taste 状态；默认写入本地歌单库（真实可回看歌单「情绪歌单·xxx」）；apply/replace_queue=true 时同时替换播放队列并播放首曲（需允许接管，未开启则只返回歌单并说明未应用）；界面会自动弹出歌单卡片（播放全部/追加队列/保存到歌单库）；写权限：只能写「情绪歌单」（lp_mood_* / 名称以「情绪歌单」开头），用户自建歌单与收藏夹对 AI 只读（可读/可播放/可入队，不能删改）",
        "args": {"mood": "情绪/场景/需求原话（「今天心情很亢奋」「想放松」「没听过的 AI 翻唱」「古风」「你喜欢什么歌给我来个20首」…）", "artist": "可选：歌手/UP/别名（如 阿梓）", "tags": "可选：逗号分隔标签（古风/戏腔/AI翻唱/电音/纯音乐…）",
                 "ai_cover": "可选 true/false：只要 AI 翻唱 / 排除 AI 翻唱", "unplayed": "可选 true/false：只要没听过的 / 只要听过的", "limit": "1~30，默认 10（也可在 mood 里写「N 首」）",
                 "apply": "默认 false；true=生成后替换播放队列并播放首曲（需允许接管）",
                 "use_bili_search": "默认 true：调用 B 站搜索并融合在线候选（失败自动降级仅本地，结果 notes 会说明）；false=只用本地曲库",
                 "taste": "默认 true：结合用户口味画像（播放足迹/点赞投币收藏/常听UP/常听时段/B站账号资料）影响关键词与打分",
                 "save_to_library": "默认 true：把生成结果写入本地歌单库 local_playlists.json（底栏「列表 → 本地歌单」可见可回看）；仅「情绪歌单」可写，用户自建歌单与收藏夹只读",
                 "replace_queue": "默认 false；true 等价于 apply=true（把这份歌单切进播放队列）"},
    },
    {
        "name": "style_set_mood", "level": "action", "executor": "backend", "need_allow_control": True,
        "arg_names": ("mood", "preset", "apply", "wait"),
        "description": "审美/氛围预设：把「五彩斑斓的黑」「赛博朋克」「高燃炸场」「温柔治愈」「古风」「深夜 emo」「极简专注」「甜/少女心」「复古怀旧」「清爽海风」「KTV聚会」等模糊感受映射为一组视觉设置并应用（主题/亮暗/舞台布局/自动强度/封面/背景/自动色调/律动抖动/外圈/背景律动/歌词版式特效/填色），返回 summary 与逐项结果；apply=false 只预览",
        "args": {"mood": "审美描述（如 五彩斑斓的黑）", "preset": "可选：预设 id（kaleido_black/cyberpunk/hype/soft_heal/guofeng_ink/midnight_emo/minimal_focus/sweet_pink/retro_warm/ocean_breeze/ktv_party/reset_default）", "apply": "默认 true", "wait": "等待前端执行秒数 0~8，默认 0"},
    },
    {
        "name": "ui_apply_setting", "level": "action", "executor": "backend", "need_allow_control": True,
        "arg_names": ("id", "value", "wait"),
        "description": "修改一个深层设置项（先用 ui_search_setting 查 id/取值/当前值）：自动音量/毛玻璃模糊/自动色调/弹幕/律动/自动舞台/封面形态/歌词版式与换句特效/描边/字号/字体/界面缩放/主题/署名行/翻译显示方式/音画偏移等白名单项；复合场景 mv_scene（MV 画面：全屏纯 MV + 首页 MV 背景 + 首页 MV 小窗，value=true）与界面面板不透明度 ui_panel_opacity（0~100，首页+全屏）也在这里改；返回真实应用结果：executed=true 才算前端已执行生效，queued=true 只表示入队待执行，偏好项为已写入 ui_prefs（下次加载/刷新生效）",
        "args": {"id": "设置项 id（ui_search_setting 返回，如 mv_scene / fx_cover_mode / fx_bg_mode / bg_mode / mv_window / ui_panel_opacity / auto_volume / bg_blur / danmaku / lyric_switch / lyric_stroke / show_credit_lines）", "value": "新值（按项校验：bool/枚举/数字；复合场景 mv_scene 传 true）", "wait": "等待前端执行秒数 0~8；不传时若前端在线会自动等约 2 秒确认 executed（想看是否真生效就别传 0）"},
    },
    {
        "name": "play_control", "level": "action", "executor": "backend", "need_allow_control": True,
        "arg_names": ("action", "value"),
        "description": "播放控制（入队 UI 指令桥 play_control → 前端既有按钮）：action=play|pause|toggle|next|prev|seek(value 秒)|volume(value 0~1)|mute(value 可选布尔，省略=切换)|shuffle(value 可选布尔，省略=切换)|repeat(value all|one|off，省略=循环切换)",
        "args": {"action": "play | pause | toggle | next | prev | seek | volume | mute | shuffle | repeat", "value": "seek: 秒数；volume: 0~1；mute/shuffle: 可选布尔；repeat: 可选 all|one|off"},
    },
    {
        "name": "search_and_play", "level": "action", "executor": "backend", "need_allow_control": True,
        "arg_names": ("query", "key"),
        "description": "找歌并播放：按 query（歌名/UP 关键词）先在本地曲库匹配（key 精确 → 标题精确/包含 → 标题模糊），本地确实没有命中时自动联网搜 B 站、取最相近的 1 首注册进内存曲库后播放（只播 1 首、不写收藏夹）；也可直接给 key（本地曲目 key 或在线 BV 号，BV 未入库会直接注册播放）。经 UI 指令桥 search_and_play 替换播放队列并播放；本地与在线都没有时才返回 not_found，并把 B 站候选（BV/标题/UP/时长）放在 suggestions 里——此时据实告诉用户没找到、把候选说出来，用户点某首就用 search_and_play{key:'BV…'} 直接播；失败不改当前播放",
        "args": {"query": "歌名/标题/UP 关键词（≤100 字）", "key": "可选：直接指定曲目 key（如 BV1xxxx）"},
    },
    {
        "name": "play_playlist", "level": "action", "executor": "backend", "need_allow_control": True,
        "arg_names": ("name", "id", "index", "append"),
        "description": "把已生成/已保存的歌单真正切到播放队列（W54）：不传 name/id = 最近一份歌单（上一轮生成的情绪歌单 → 本地歌单库里最近更新的情绪歌单 → 本地库第一个歌单）；经 UI 指令桥 playlist_apply → 前端先注册曲目（含未入库的在线 BV）再 __bmMain.replaceQueuePlay 替换队列并从 index 首开始播放（append=true 追加到队尾不打断当前播放）；成功后歌单卡片置「已应用 · 正在播放」并自动打开底栏「列表 → 当前队列」。「切到对应的歌单/切到刚才的歌单/播放这个歌单/直接播放歌单」必须用本工具，不要用 play_control（play_control 只能 播放/暂停/上下首/音量/随机/循环，不能切换歌单）",
        "args": {"name": "歌单名（可选；支持包含匹配，如「情绪歌单」「高燃」）", "id": "歌单 id（可选，如 lp_mood_xxx）",
                 "index": "从第几首开始播（0 起，默认 0）", "append": "true=追加到当前队列末尾（不打断当前播放）；默认 false=替换当前队列并播放"},
    },
)
TOOL_MAP = {t["name"]: t for t in TOOLS}

_FORBIDDEN_NAMES = set(getattr(mvp, "FORBIDDEN_TOOL_NAMES", ()) or ())
_FORBIDDEN_PARAMS = set(getattr(mvp, "FORBIDDEN_PARAM_NAMES", ()) or ()) | {
    "force", "pipe", "align", "linewise", "interrupt", "replace", "all", "enforce_lru", "undo"}

# ---------------------------------------------------------------- 脱敏
_SENS_PATTERNS = (
    (re.compile(r"(?i)\b(sessdata|bili_jct|dedeuserid|dedeuserid__ckmd5|buvid3|sid|b_nut|authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|cookie|password)\b\s*[:=]\s*[^;\s,}&]+"), r"\1=[已脱敏]"),
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}"), "Bearer [已脱敏]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "[key已脱敏]"),
)
_THINK_RE = re.compile(r"<think>[\s\S]*?</think>", re.I)


def _censor(text, maxlen=240):
    s = str(text == None and "" or text) if not isinstance(text, str) else text
    for pat, rep in _SENS_PATTERNS:
        s = pat.sub(rep, s)
    s = s.replace("\r", " ").replace("\n", " ").strip()
    if maxlen and len(s) > maxlen:
        s = s[:maxlen] + "…"
    return s


# ---------------------------------------------------------------- 数据只读辅助
def _data_dir():
    env = str(os.environ.get("BM_ASSISTANT_DATA_DIR") or "").strip()
    if env and os.path.isdir(env):
        return env
    cands = []
    if bridge is not None:
        try:
            cands.append(os.path.dirname(os.path.abspath(bridge.__file__)))
        except Exception:
            pass
    cands.append(_MOD_DIR)
    for d in cands:
        if os.path.isfile(os.path.join(d, "library.json")):
            return d
    return cands[0] if cands else _MOD_DIR


_LIB_LOCK = threading.RLock()
_LIB_CACHE = {"mtime": 0.0, "by_key": {}, "items": []}


def _load_library():
    """只读 library.json（按 mtime 缓存），仅抽取白名单字段，绝不保留 cookie 等敏感字段。"""
    path = os.path.join(_data_dir(), "library.json")
    try:
        mt = os.path.getmtime(path)
    except Exception:
        return _LIB_CACHE
    with _LIB_LOCK:
        if _LIB_CACHE["mtime"] == mt and _LIB_CACHE["items"] is not None:
            return _LIB_CACHE
        by_key = {}
        items = []
        try:
            with open(path, "r", encoding="utf-8") as f:
                lib = json.load(f)
            seq = lib.get("items") if isinstance(lib, dict) else (lib if isinstance(lib, list) else [])
            for it in seq or []:
                if not isinstance(it, dict):
                    continue
                meta = {
                    "key": str(it.get("key") or ""),
                    "bvid": str(it.get("bvid") or ""),
                    "title": _censor(it.get("title") or "", 120),
                    "upper": _censor(it.get("upper") or "", 60),
                    "duration": it.get("duration") or 0,
                    "folder_name": _censor(it.get("folder_name") or "", 40),
                }
                if not meta["key"] and not meta["bvid"]:
                    continue
                items.append(meta)
                if meta["key"]:
                    by_key[meta["key"]] = meta
                if meta["bvid"] and meta["bvid"] not in by_key:
                    by_key[meta["bvid"]] = meta
        except Exception:
            pass
        _LIB_CACHE["mtime"] = mt
        _LIB_CACHE["by_key"] = by_key
        _LIB_CACHE["items"] = items
        return _LIB_CACHE


def _lib_item(key):
    k = _safe_key(key)
    if not k:
        return None
    by_key = _load_library().get("by_key") or {}
    if k in by_key:
        return by_key[k]
    head = k.split("#", 1)[0]
    if head in by_key:
        return by_key[head]
    for kk, v in by_key.items():
        if kk.startswith(head) and len(head) >= 8:
            return v
    return None


def _safe_key(v):
    s = str(v or "").strip()
    s = re.sub(r"[^0-9A-Za-z_#\-]+", "", s)
    return s[:64]


def _int_arg(v, lo, hi, d):
    try:
        n = int(float(v))
    except Exception:
        n = d
    return max(lo, min(hi, n))


def _lyric_file(key):
    k = _safe_key(key)
    if not k:
        return ""
    lp = os.path.join(_data_dir(), "lyrics", k + ".json")
    if os.path.isfile(lp):
        return lp
    alt = os.path.join(_data_dir(), "lyrics", k + ".songid_lyric.json")
    return alt if os.path.isfile(alt) else ""


def _read_lyric_texts(key, limit=120):
    lp = _lyric_file(key)
    if not lp:
        return [], ""
    try:
        with open(lp, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return [], ""
    texts = []
    for ln in (data.get("lines") or [])[:limit]:
        if isinstance(ln, (list, tuple)) and len(ln) >= 2:
            tx = str(ln[1] or "").strip()
        elif isinstance(ln, dict):
            tx = str(ln.get("text") or "").strip()
        else:
            tx = str(ln or "").strip()
        if tx:
            texts.append(tx[:120])
    return texts, os.path.basename(lp)


# ---------------------------------------------------------------- 上下文清洗
def _clean_context(raw):
    c = raw if isinstance(raw, dict) else {}
    out = {}
    out["curKey"] = _safe_key(c.get("curKey") or c.get("key"))
    out["title"] = _censor(c.get("title") or "", 120)
    out["scene"] = _censor(c.get("scene") or "", 40)
    for k in ("time", "duration"):
        try:
            out[k] = round(float(c.get(k)), 2)
        except Exception:
            pass
    try:
        if c.get("lyric_lines_count") is not None:
            out["lyric_lines_count"] = _int_arg(c.get("lyric_lines_count"), 0, 5000, 0)
    except Exception:
        pass
    if isinstance(c.get("playing"), bool):
        out["playing"] = c["playing"]
    lines = c.get("lyric_lines")
    if isinstance(lines, list) and lines:
        arr = []
        for x in lines[:120]:
            if isinstance(x, (list, tuple)) and len(x) >= 2:
                try:
                    arr.append([round(float(x[0]), 2), str(x[1] or "")[:120]])
                except Exception:
                    arr.append([0.0, str(x[1] or "")[:120]])
            elif isinstance(x, dict):
                try:
                    arr.append([round(float(x.get("t") or 0), 2), str(x.get("text") or "")[:120]])
                except Exception:
                    arr.append([0.0, str(x.get("text") or "")[:120]])
            else:
                arr.append(str(x or "")[:120])
        if arr:
            out["lyric_lines"] = arr
    return out


# ---------------------------------------------------------------- 只读工具实现
def tool_get_now_playing(args, ctx):
    ctx = ctx if isinstance(ctx, dict) else {}
    key = _safe_key(args.get("key") or ctx.get("curKey"))
    meta = _lib_item(key) if key else None
    info = {
        "key": key,
        "title": _censor(ctx.get("title") or (meta or {}).get("title") or "", 120),
        "upper": (meta or {}).get("upper") or "",
        "duration_sec": ctx.get("duration") or (meta or {}).get("duration") or 0,
        "position_sec": ctx.get("time"),
        "playing": ctx.get("playing"),
        "scene": ctx.get("scene") or "",
        "lyric_lines_count": ctx.get("lyric_lines_count"),
    }
    if key:
        ly = tool_get_lyric_status({"key": key}, ctx)
        info["lyric"] = {k: ly.get(k) for k in ("exists", "lines_count", "first_line", "source", "match") if k in ly}
    return {
        "ok": True, "now_playing": info,
        "source": "frontend.contex" + "t+library.json" if ctx else "library.json",
        "note": "" if ctx else "未收到前端播放上下文，仅返回曲库/歌词缓存信息",
    }


def tool_get_recent_logs(args, ctx):
    lim = _int_arg(args.get("limit"), 1, 50, 10)
    kind = str(args.get("kind") or "").strip().lower()[:60]
    if not kind:
        kind = "lyric,asr,songid,strip,play,op,sys"
    if not re.match(r"^[a-z0-9_,]+$", kind):
        kind = "lyric,asr,songid,strip,play,op,sys"
    kw = _censor(args.get("kw") or "", 40)
    try:
        import moni_log as _ml  # type: ignore
        evs = _ml.query_logs(limit=lim, kind=kind, kw=kw)
    except Exception as e:
        return {"ok": False, "error": "logs_unavailable: %s" % type(e).__name__, "items": []}
    items = []
    for ev in (evs or [])[:lim]:
        if not isinstance(ev, dict):
            continue
        items.append({
            "time": str(ev.get("time") or ""),
            "kind": str(ev.get("kind") or ""),
            "kind_label": _censor(ev.get("kind_label") or "", 20),
            "name": _censor(ev.get("name") or "", 80),
            "status": str(ev.get("status") or ""),
            "duration_ms": ev.get("duration_ms"),
            "detail": _censor(ev.get("detail") or "", 180),
            "files": [_censor(p, 160) for p in (ev.get("files") or [])][:3],
        })
    return {"ok": True, "count": len(items), "kind": kind, "kw": kw, "source": "moni_log.query_logs", "items": items}


def tool_get_lyric_status(args, ctx):
    ctx = ctx if isinstance(ctx, dict) else {}
    key = _safe_key(args.get("key") or ctx.get("curKey"))
    if not key:
        return {"ok": False, "error": "missing_key", "hint": "未指定歌曲 key 且无当前播放上下文"}
    lp = _lyric_file(key)
    if not lp:
        return {"ok": True, "key": key, "exists": False, "path": "", "lines_count": 0,
                "note": "本地 lyrics/ 缓存中没有该曲歌词文件"}
    try:
        size = os.path.getsize(lp)
        with open(lp, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        return {"ok": False, "key": key, "exists": True, "error": "lyric_read_failed: %s" % type(e).__name__}
    lines = data.get("lines") if isinstance(data, dict) else []
    lines = lines if isinstance(lines, list) else []
    texts = []
    for ln in lines[:200]:
        if isinstance(ln, (list, tuple)) and len(ln) >= 2:
            tx = str(ln[1] or "").strip()
        elif isinstance(ln, dict):
            tx = str(ln.get("text") or "").strip()
        else:
            tx = str(ln or "").strip()
        if tx:
            texts.append(tx)
    return {
        "ok": True, "key": key, "exists": True, "file": os.path.basename(lp),
        "size_bytes": size, "lines_count": len(lines),
        "first_line": _censor(texts[0] if texts else "", 80),
        "last_line": _censor(texts[-1] if texts else "", 80),
        "has_time": bool(data.get("has_time")) if isinstance(data, dict) else False,
        "source": _censor((data.get("source_name") or data.get("source") or "") if isinstance(data, dict) else "", 60),
        "match": _censor((data.get("match") or "") if isinstance(data, dict) else "", 100),
    }


def tool_search_lyric_web(args, ctx):
    ctx = ctx if isinstance(ctx, dict) else {}
    key = _safe_key(args.get("key") or "")
    kw = _censor(args.get("kw") or args.get("q") or args.get("title") or "", 40)
    hits = []
    seen = set()

    def _hit(meta, source):
        k = str((meta or {}).get("key") or "")
        if not k or k in seen:
            return
        seen.add(k)
        lp = _lyric_file(k)
        n = 0
        if lp:
            try:
                with open(lp, "r", encoding="utf-8") as f:
                    d = json.load(f)
                n = len(d.get("lines") or []) if isinstance(d, dict) else 0
            except Exception:
                n = 0
        hits.append({"key": k, "title": _censor((meta or {}).get("title") or "", 100),
                     "upper": (meta or {}).get("upper") or "", "duration": (meta or {}).get("duration") or 0,
                     "lyric_cached": bool(lp), "lyric_lines": n, "match_by": source})

    if key:
        m = _lib_item(key)
        _hit(m or {"key": key}, "key")
    if kw:
        low = kw.lower()
        cnt = 0
        for it in (_load_library().get("items") or []):
            if low in (it.get("title") or "").lower() or low in (it.get("upper") or "").lower():
                _hit(it, "title")
                cnt += 1
                if cnt >= 8:
                    break
    # 候选原词缓存（桥接只写系统临时目录）
    cand_dir = str(os.environ.get("BM_LLM_CAND_CACHE_DIR") or "").strip()
    dirs = []
    if cand_dir:
        dirs.append(cand_dir)
    try:
        import tempfile
        dirs.append(os.path.join(tempfile.gettempdir(), "bm_llm_lyric_cands"))
    except Exception:
        pass
    cand_files = []
    for d in dirs:
        try:
            if not os.path.isdir(d):
                continue
            for fn in os.listdir(d)[:400]:
                if not fn.endswith(".json"):
                    continue
                if (key and key in fn) or (kw and kw.lower() in fn.lower()):
                    cand_files.append(os.path.join(d, fn))
        except Exception:
            continue
    return {"ok": True, "online": False, "kw": kw, "key": key, "hits": hits[:10],
            "candidate_cache_files": [os.path.basename(p) for p in cand_files[:8]],
            "note": "仅本地检索（library.json + lyrics 缓存 + 候选缓存），未联网抓取网页原词"}


_READ_TOOLS = {
    "get_now_playing": tool_get_now_playing,
    "get_recent_logs": tool_get_recent_logs,
    "get_lyric_status": tool_get_lyric_status,
    "search_lyric_web": tool_search_lyric_web,
}


# ---------------------------------------------------------------- W52：情绪歌单 / 曲库检索 / 审美预设 / 深层设置
def _mood_api():
    """延迟导入 mood_playlist_api（与 assistant_api 同目录；不可用返回 None，工具降级为清晰错误）。"""
    try:
        import mood_playlist_api as _m  # type: ignore
        return _m
    except Exception:
        return None


def _mood_unavailable():
    return {"ok": False, "error": "mood_module_unavailable",
            "hint": "未找到 mood_playlist_api 模块（需复制到 bili_music/ 并重启后台）；本次未执行任何操作"}


def _mood_trim_songs(items, n=12):
    out = []
    for it in (items or [])[:n]:
        if not isinstance(it, dict):
            continue
        is_bili = bool(it.get("online") or it.get("source") == "bili")
        row = {
            "key": _censor(it.get("key") or "", 40), "title": _censor(it.get("title") or "", 100),
            "upper": _censor(it.get("upper") or "", 30),
            "duration": it.get("duration"), "duration_text": it.get("duration_text") or "",
            "source": ("bili" if is_bili else "local"), "online": is_bili,
            "tags": [str(x)[:16] for x in (it.get("tags") or [])][:6],
            "is_ai_cover": bool(it.get("is_ai_cover")),
            "played": bool(it.get("played")), "play_count": int(it.get("play_count") or 0),
        }
        if it.get("folder"):
            row["folder"] = _censor(it.get("folder"), 20)
        if it.get("cover"):
            row["cover"] = _censor(it.get("cover"), 300)
        if int(it.get("play") or 0) > 0:
            row["play"] = int(it.get("play") or 0)
        if it.get("aid"):
            row["aid"] = int(it.get("aid") or 0)
        if it.get("query"):
            row["query"] = _censor(it.get("query"), 40)
        if it.get("reason"):
            row["reason"] = _censor(it.get("reason"), 140)
        if it.get("match"):
            row["match"] = [_censor(x, 30) for x in (it.get("match") or [])[:3]]
        out.append(row)
    return out


def tool_search_songs(args, ctx, allow=None):
    m = _mood_api()
    if m is None:
        return _mood_unavailable()
    _lim = _int_arg(args.get("limit"), 1, 30, 10)
    r = m.search_songs(query=args.get("query") or args.get("q") or "", artist=args.get("artist") or "",
                       tag=args.get("tag") or args.get("tags") or "", cover=args.get("cover") or "any",
                       unplayed=args.get("unplayed"), min_duration=args.get("min_duration"),
                       max_duration=args.get("max_duration"), folder=args.get("folder") or "",
                       limit=_lim, sort=args.get("sort") or "relevance")
    if not isinstance(r, dict) or r.get("ok") is not True:
        return r if isinstance(r, dict) else {"ok": False, "error": "search_songs_failed"}
    _cnt = int(r.get("count") or 0)
    return {
        "ok": True, "count": r.get("count"), "total_matched": r.get("total_matched"),
        "summary_text": "严格命中 %d 首（请求上限 %d 首）" % (_cnt, _lim),
        "query": _censor(r.get("query") or "", 50), "artist": _censor(r.get("artist") or "", 24),
        "tags": r.get("tags") or [], "cover": r.get("cover"), "unplayed": r.get("unplayed"),
        "items": _mood_trim_songs(r.get("items"), 12),
        "note": "本地检索（library.json + play_history.db 只读）；tags 为派生标签（曲库无 tags 字段）；回复里的首数必须照抄 summary_text/count，不能把请求上限说成命中数",
    }


def tool_list_library_facets(args, ctx, allow=None):
    m = _mood_api()
    if m is None:
        return _mood_unavailable()
    r = m.library_facets(top=_int_arg(args.get("top"), 1, 50, 15))
    if not isinstance(r, dict) or r.get("ok") is not True:
        return r if isinstance(r, dict) else {"ok": False, "error": "library_facets_failed"}
    return {k: r.get(k) for k in ("ok", "total", "music_like", "played", "unplayed", "folders", "uppers", "tnames",
                                  "tags", "keywords", "history", "note") if k in r}


def tool_ui_search_setting(args, ctx, allow=None):
    m = _mood_api()
    if m is None:
        return _mood_unavailable()
    r = m.settings_catalog(query=args.get("query") or args.get("q") or "", group=args.get("group") or "")
    items = []
    for e in (r.get("items") or [])[:8]:
        row = {k: e.get(k) for k in ("id", "zh", "group", "value_type", "values", "current", "apply_via", "pref_key",
                                     "mcp_tool", "commands", "note") if e.get(k) not in (None, "")}
        items.append(row)
    return {"ok": True, "query": _censor(r.get("query") or "", 30), "count": r.get("count"), "total": r.get("total"),
            "groups": r.get("groups") or [], "items": items,
            "keyword_routes": r.get("keyword_routes") or [],
            "note": "改值用 ui_apply_setting{id, value}；apply_via=mcp_tool 的只能由 AI 能力面板或对应 MCP 工具调整（本工具不会代改）。MV 画面→mv_scene；界面透明度（首页+全屏）→ui_panel_opacity；keyword_routes 里列了该用/不该用/易混项"}


def _truthy_default(v, default=True):
    """W54：缺省取 default；布尔/0-1/字符串按真值解析。"""
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


def tool_create_mood_playlist(args, ctx, allow=False):
    m = _mood_api()
    if m is None:
        return _mood_unavailable()
    want_apply = (args.get("apply") is True) or (args.get("replace_queue") is True)
    lim = _int_arg(args.get("limit"), 1, 30, 10)
    if args.get("limit") in (None, ""):
        lim = None  # 让 mood 文本里的「N 首」生效
    # W54：默认 = 真的调 B 站搜索 + 结合用户口味画像 + 存入本地歌单库（显式传 false 才关）
    use_bili = _truthy_default(args.get("use_bili_search"), True)
    use_taste = _truthy_default(args.get("taste"), True)
    save_lib = _truthy_default(args.get("save_to_library"), True)
    _wait_s = 0.0
    if want_apply and allow is True:
        # W54 守门：要让前端真的把歌单写进队列并播放，就得等回执（在线才等，最多 2s）——否则 applied 只是「已入队」
        try:
            _wait_s = 2.0 if m.ui_frontend_online() else 0.0
        except Exception:
            _wait_s = 0.0
    r = m.create_mood_playlist(mood=args.get("mood") or "", artist=args.get("artist") or "",
                               tags=args.get("tags") or "", ai_cover=args.get("ai_cover"),
                               unplayed=args.get("unplayed"), limit=lim,
                               apply=want_apply, allow_apply=(allow is True), wait_s=_wait_s,
                               use_bili_search=use_bili, taste=use_taste, save_to_library=save_lib)
    if not isinstance(r, dict) or r.get("ok") is not True:
        return r if isinstance(r, dict) else {"ok": False, "error": "create_mood_playlist_failed"}
    _cnt = int(r.get("count") or 0)
    _req = r.get("requested")
    _sum = r.get("summary_text") or ("严格命中 %d 首（请求上限 %s 首）" % (_cnt, (_req if _req is not None else "?")))
    out = {
        "ok": True, "name": r.get("name") or "", "interpreted": r.get("interpreted") or {},
        "count": r.get("count"), "requested": _req, "total_candidates": r.get("total_candidates"),
        "summary_text": _censor(_sum, 240),
        "count_rule": "回复里的首数必须逐字引用 summary_text / count：count 是严格命中数，requested 只是请求上限，不能把上限说成命中数",
        "funnel": r.get("funnel") or {}, "playlist": _mood_trim_songs(r.get("playlist"), 30),
        "sources": r.get("sources") or {}, "saved": r.get("saved") or {},
        "library_playlist": r.get("library_playlist") or {},
        "applied": bool(r.get("applied")), "applied_confirmed": False,
        "notes": [_censor(x, 160) for x in (r.get("notes") or [])][:8],
        "write_scope": {"writable": ["情绪歌单（lp_mood_*）"],
                        "readonly": ["本地自建歌单", "❤ 我喜欢", "每日推荐快照"],
                        "readonly_reason": "用户自建歌单与收藏夹对 AI 只读：可读取/播放/入队，不能删除、改名或改动曲目"},
    }
    bs = r.get("bili_search")
    if isinstance(bs, dict):
        out["bili_search"] = {k: bs.get(k) for k in ("requested", "ok", "queries", "fetched", "used", "filtered", "errors", "note") if k in bs}
    ts = r.get("taste")
    if isinstance(ts, dict):
        out["taste"] = {k: ts.get(k) for k in ("used", "available", "headline", "top_tags", "top_uppers", "liked_count", "hours", "duration_bucket", "account") if k in ts}
    if r.get("suggestion"):
        out["suggestion"] = r.get("suggestion")
    if r.get("online_candidates"):
        out["online_candidates"] = r.get("online_candidates")
    ar = r.get("apply_result")
    if isinstance(ar, dict):
        out["apply_result"] = {k: ar.get(k) for k in ("ok", "error", "executed", "queued", "ui_id", "hint", "status", "frontend_online") if k in ar}
        out["applied_confirmed"] = bool(ar.get("ok") and ar.get("executed"))
    if want_apply and not allow:
        out["apply_note"] = "用户未开启「允许 AI 接管操作」：歌单已生成但未应用到播放队列（回复里要说明未应用；界面歌单卡片可点「播放全部（替换队列）」由用户直接生效）。"
    elif want_apply and out["applied"] and not out["applied_confirmed"]:
        out["apply_note"] = "「应用歌单」指令已入队，但前端尚未回执确认执行：回复只能说已提交/已入队，不能说已在播放。"
    elif want_apply and out["applied_confirmed"]:
        out["apply_note"] = "前端已确认：队列已替换为本次歌单并开始播放首曲。"
    return out


def tool_style_set_mood(args, ctx, allow=None):
    m = _mood_api()
    if m is None:
        return _mood_unavailable()
    mood = str(args.get("mood") or "").strip()[:120]
    preset = str(args.get("preset") or "").strip()[:40]
    if not mood and not preset:
        sup = []
        try:
            sup = [{"id": p["id"], "label": p["label"]} for p in (m.VISUAL_MOOD_PRESETS or ())]
        except Exception:
            sup = []
        return {"ok": False, "error": "missing_mood", "supported": sup,
                "hint": "mood 需为非空描述（如「五彩斑斓的黑」「高燃炸场」「温柔治愈」），或 preset 指定预设 id"}
    w_raw = args.get("wait")
    if w_raw in (None, ""):
        try:
            wait = 2.0 if ((args.get("apply") is not False) and m.ui_frontend_online()) else 0.0
        except Exception:
            wait = 0.0
    else:
        try:
            wait = float(w_raw or 0)
        except Exception:
            wait = 0.0
    r = m.style_mood(mood=mood, apply=(args.get("apply") is not False), wait_s=max(0.0, min(8.0, wait)), preset=preset)
    if not isinstance(r, dict):
        return {"ok": False, "error": "style_apply_failed"}
    if r.get("ok") is not True:
        return {k: r.get(k) for k in ("ok", "error", "hint", "supported", "detail") if k in r}
    results = []
    for x in (r.get("results") or [])[:20]:
        if isinstance(x, dict):
            results.append({k: x.get(k) for k in ("action", "args", "ok", "ui_id", "queued", "executed", "error") if k in x})
    out = {
        "ok": True, "preset": r.get("preset"), "summary": r.get("summary") or [],
        "applied": bool(r.get("applied")), "applied_count": r.get("applied_count"),
        "changes": [{k: c.get(k) for k in ("action", "args")} for c in (r.get("changes") or [])][:20],
        "dry_run": bool(r.get("dry_run")), "note": _censor(r.get("note") or "", 120),
    }
    if results:
        out["results"] = results
    return out


def tool_ui_apply_setting(args, ctx, allow=None):
    m = _mood_api()
    if m is None:
        return _mood_unavailable()
    sid = args.get("id") or args.get("setting") or ""
    if not sid:
        return {"ok": False, "error": "missing_setting_id", "hint": "先调用 ui_search_setting 查设置项 id，再传 id + value"}
    if args.get("value") is None or args.get("value") == "":
        return {"ok": False, "error": "missing_value", "hint": "传 id + value（取值类型/范围见 ui_search_setting）"}
    w_raw = args.get("wait")
    if w_raw in (None, ""):
        # W54：模型没显式传 wait 时——前端在线就等约 2 秒拿真实回执（executed=true/false），避免把 queued 当已生效
        try:
            wait = 2.0 if m.ui_frontend_online() else 0.0
        except Exception:
            wait = 0.0
    else:
        try:
            wait = float(w_raw or 0)
        except Exception:
            wait = 0.0
    r = m.apply_setting(sid, args.get("value"), wait_s=max(0.0, min(8.0, wait)))
    if not isinstance(r, dict):
        return {"ok": False, "error": "apply_setting_failed"}
    out = {k: r.get(k) for k in ("ok", "error", "executed", "queued", "ui_id", "setting", "value", "previous",
                                 "command", "saved", "hint", "note", "mcp_tool", "mcp_args", "values", "mode",
                                 "suggestions") if k in r}
    for k in ("applied_count", "executed_count", "queued_count", "ui_ids", "total"):
        if k in r:
            out[k] = r[k]
    if isinstance(r.get("results"), list):
        out["results"] = [{kk: x.get(kk) for kk in ("action", "args", "ok", "executed", "queued", "ui_id", "error") if kk in x}
                          for x in r["results"][:8] if isinstance(x, dict)]
        out["commands"] = out["results"]
    return out


def _ui_cmd_tool(action, payload, wait_s=None):
    """经 mood_playlist_api 的 UI 桥分发既有动作（clean_action 白名单校验 + 入队）。
    W54：wait_s 缺省时——前端在线则入队后再等最多 2 秒拿真实回执（executed/noop/result 可见）；不在线立即返回 queued。"""
    m = _mood_api()
    if m is None:
        return _mood_unavailable()
    clean, err = m._ui_clean(action, payload)
    if err:
        return {"ok": False, "error": "invalid_args", "detail": err, "action": action}
    r = m.dispatch_ui(action, clean, wait_s=max(0.0, min(8.0, float(wait_s or 0))))
    if wait_s is None and isinstance(r, dict) and r.get("ok") and r.get("queued") and not r.get("executed") and r.get("frontend_online"):
        try:
            r2 = m.ui_wait_result(r.get("ui_id"), 2.0)
        except Exception:
            r2 = {}
        if r2.get("executed"):
            r.update({"executed": True, "queued": False, "ok": bool(r2.get("ok")),
                      "status": r2.get("status"), "result": r2.get("result"),
                      "error": "" if r2.get("ok") else (r2.get("error") or "frontend_command_failed")})
    return r


def tool_play_control(args, ctx, allow=None):
    ac = str(args.get("action") or "").strip().lower()
    if not ac:
        return {"ok": False, "error": "missing_action", "hint": "action 需为 play|pause|toggle|next|prev|seek|volume|mute|shuffle|repeat"}
    payload = {"action": ac}
    if args.get("value") not in (None, ""):
        payload["value"] = args.get("value")
    r = _ui_cmd_tool("play_control", payload)
    if not isinstance(r, dict):
        return {"ok": False, "error": "play_control_failed"}
    out = {k: r.get(k) for k in ("ok", "error", "detail", "ui_id", "queued", "executed", "frontend_online", "status", "note") if k in r}
    out["action"] = ac
    out["args"] = r.get("args") or payload
    if r.get("result") is not None:
        out["result"] = r.get("result")
    return out


def tool_search_and_play(args, ctx, allow=None):
    payload = {}
    q = str(args.get("query") or "").strip()[:100]
    k = _safe_key(args.get("key") or "")
    if q:
        payload["query"] = q
    if k:
        payload["key"] = k
    if not payload:
        return {"ok": False, "error": "missing_query_or_key", "hint": "query 或 key 至少给一个"}
    r = _ui_cmd_tool("search_and_play", payload)
    # W60：本地没命中时前端要联网搜 B 站再回执，比默认 2 秒确认慢；前端在线就再补等最多 6 秒拿真实结果（含 not_found 的候选）
    if isinstance(r, dict) and r.get("ok") and r.get("queued") and not r.get("executed") and r.get("frontend_online"):
        try:
            _r2 = _mood_api().ui_wait_result(r.get("ui_id"), 6.0)
        except Exception:
            _r2 = {}
        if isinstance(_r2, dict) and _r2.get("executed"):
            r.update({"executed": True, "queued": False, "ok": bool(_r2.get("ok")),
                      "status": _r2.get("status"), "result": _r2.get("result"),
                      "error": "" if _r2.get("ok") else (_r2.get("error") or "frontend_command_failed")})
    if not isinstance(r, dict):
        return {"ok": False, "error": "search_and_play_failed"}
    out = {kk: r.get(kk) for kk in ("ok", "error", "detail", "ui_id", "queued", "executed", "frontend_online", "status", "note") if kk in r}
    out["args"] = r.get("args") or payload
    if r.get("result") is not None:
        out["result"] = r.get("result")
    return out


def tool_get_user_taste(args, ctx, allow=None):
    """W54：用户口味画像（只读本地文件；不联网）。"""
    m = _mood_api()
    if m is None:
        return _mood_unavailable()
    r = m.get_user_taste(top=_int_arg(args.get("top"), 3, 20, 8))
    if not isinstance(r, dict) or r.get("ok") is not True:
        return r if isinstance(r, dict) else {"ok": False, "error": "get_user_taste_failed"}
    out = {k: r.get(k) for k in ("ok", "available", "summary", "sources", "search_keywords", "notes", "privacy") if k in r}
    sm = out.get("summary")
    if isinstance(sm, dict) and sm.get("headline"):
        sm = dict(sm)
        sm["headline"] = _censor(sm.get("headline"), 300)
        out["summary"] = sm
    return out


def tool_search_bili(args, ctx, allow=None):
    """W54：B 站搜索（在线只读）。"""
    m = _mood_api()
    if m is None:
        return _mood_unavailable()
    q = str(args.get("query") or args.get("q") or "").strip()[:80]
    if not q:
        return {"ok": False, "error": "missing_query", "hint": "query 需为搜索关键词（歌名/歌手/曲风，如「高燃 战歌」「阿梓 AI翻唱」）"}
    r = m.search_bili(query=q, limit=_int_arg(args.get("limit"), 1, 30, 10),
                      min_duration=args.get("min_duration"), max_duration=args.get("max_duration"),
                      music_only=_truthy_default(args.get("music_only"), True))
    if not isinstance(r, dict):
        return {"ok": False, "error": "search_bili_failed"}
    if r.get("ok") is not True:
        return {k: r.get(k) for k in ("ok", "error", "query", "errors", "hint", "online") if k in r}
    items = []
    for it in (r.get("items") or [])[:12]:
        row = {k: it.get(k) for k in ("key", "duration", "duration_text", "play", "cat", "music_kind", "in_library", "url") if it.get(k) not in (None, "")}
        row["title"] = _censor(it.get("title") or "", 90)
        row["upper"] = _censor(it.get("upper") or "", 30)
        row["source"] = "bili"
        if it.get("reason"):
            row["reason"] = _censor(it.get("reason"), 110)
        items.append(row)
    return {"ok": True, "query": _censor(r.get("query") or "", 60), "online": True, "fetched": r.get("fetched"),
            "count": r.get("count"), "total_candidates": r.get("total_candidates"), "items": items,
            "filtered": r.get("filtered") or {}, "errors": r.get("errors") or [], "note": r.get("note") or ""}


def tool_play_playlist(args, ctx, allow=False):
    """W54：把已生成/已保存的歌单真正切到播放队列（替换或追加）。"""
    m = _mood_api()
    if m is None:
        return _mood_unavailable()
    name = str(args.get("name") or "").strip()[:60]
    pid = str(args.get("id") or "").strip()[:60]
    idx = _int_arg(args.get("index"), 0, 49, 0)
    append = bool(args.get("append") is True)
    r = m.play_playlist(name=name, id=pid, index=idx, append=append, allow_apply=(allow is True), wait_s=0.0)
    if not isinstance(r, dict):
        return {"ok": False, "error": "play_playlist_failed"}
    out = {k: r.get(k) for k in ("ok", "error", "executed", "queued", "ui_id", "hint", "status", "frontend_online", "playlist", "result") if k in r}
    out["append"] = append
    ar = r.get("apply_result")
    if isinstance(ar, dict):
        out["apply_result"] = {k: ar.get(k) for k in ("ok", "error", "queued", "executed", "ui_id", "status", "hint") if k in ar}
    return out


_MOOD_TOOLS = {
    "search_songs": tool_search_songs,
    "list_library_facets": tool_list_library_facets,
    "ui_search_setting": tool_ui_search_setting,
    "get_user_taste": tool_get_user_taste,
    "search_bili": tool_search_bili,
    "create_mood_playlist": tool_create_mood_playlist,
    "style_set_mood": tool_style_set_mood,
    "ui_apply_setting": tool_ui_apply_setting,
    "play_control": tool_play_control,
    "search_and_play": tool_search_and_play,
    "play_playlist": tool_play_playlist,
}

# ---------------------------------------------------------------- 操作工具：校对
PROOFREAD_SYS = (
    "你是歌词文本校对助手。只做保守校对，不重写歌词、不创作、不翻译，不要输出思考过程。\n"
    "逐行检查：1) 作词/作曲/编曲/制作/字幕组/广告/来源署名等非歌词行（建议删除）；2) 行首序号、时间轴标签、空行；"
    "3) 明显错别字/OCR 误字/繁简混用/多余空格/重复行。\n"
    '只输出一个紧凑 JSON 对象（不要 Markdown、不要缩进换行、总长不超过 500 字），格式：{"summary":"一句话结论（40字内）",'
    '"issues":[{"line":行号,"type":"credit|typo|spacing|empty|duplicate|other","before":"原句","after":"建议句（删除则为空字符串）","note":"理由（15字内）"}]}\n'
    "最多列 12 条问题；没有问题时 issues 为 []；不要把整首歌词抄回来，不要输出 suggested_lines 字段。"
)


def _proofread(pid_getter, ctx, args):
    ctx = ctx if isinstance(ctx, dict) else {}
    key = _safe_key(args.get("key") or ctx.get("curKey"))
    max_lines = _int_arg(args.get("max_lines"), 1, 60, 40)
    texts = []
    src = ""
    lines = ctx.get("lyric_lines") if isinstance(ctx.get("lyric_lines"), list) else []
    for x in lines[:120]:
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            tx = str(x[1] or "").strip()
        elif isinstance(x, dict):
            tx = str(x.get("text") or "").strip()
        else:
            tx = str(x or "").strip()
        if tx:
            texts.append(tx[:120])
    if texts:
        src = "context.lyric_lines"
    if not texts and key:
        texts, fn = _read_lyric_texts(key, limit=120)
        if texts:
            src = "lyrics/%s" % fn
    if not texts:
        return {"ok": False, "error": "no_lyric_text",
                "hint": "当前没有可校对的歌词文本（前端未传 lyric_lines 且本地缓存无该曲歌词）"}
    texts = texts[:max_lines]
    title = _censor(ctx.get("title") or "", 80) or (key or "未命名")
    numbered = "\n".join("%d. %s" % (i + 1, t) for i, t in enumerate(texts))
    messages = [
        {"role": "system", "content": PROOFREAD_SYS},
        {"role": "user", "content": "歌名：%s\n歌词共 %d 行（每行格式「行号. 歌词」）：\n%s" % (title, len(texts), numbered)},
    ]
    pid = pid_getter()
    if not pid:
        return {"ok": False, "error": "provider_unavailable"}
    r = _call_llm(pid, messages, max_tokens=700, temperature=0.1)
    if not r.get("ok"):
        return {"ok": False, "error": "proofread_llm_failed", "detail": r.get("error"), "provider": pid,
                "usage": r.get("usage") or {}}
    content = str(r.get("content") or "")
    obj = _extract_json(content)
    out = {"ok": True, "preview_only": True, "written": False, "key": key, "source": src,
           "lines_checked": len(texts), "provider": pid, "usage": r.get("usage") or {},
           "elapsed_sec": r.get("elapsed_sec"), "finish_reason": r.get("finish_reason")}
    if isinstance(obj, dict):
        out["summary"] = _censor(obj.get("summary") or "", 200)
        issues = []
        for it in (obj.get("issues") or [])[:12]:
            if not isinstance(it, dict):
                continue
            issues.append({
                "line": _int_arg(it.get("line"), 0, len(texts), 0),
                "type": _censor(it.get("type") or "other", 16),
                "before": _censor(it.get("before") or "", 120),
                "after": _censor(it.get("after") if it.get("after") is not None else "", 120),
                "note": _censor(it.get("note") or "", 80),
            })
        out["issues"] = issues
        out["parsed"] = True
    else:
        out["parsed"] = False
        out["summary"] = _censor(content, 300)
        out["raw_preview"] = _censor(content, 300)
        out["issues"] = []
        out["truncated"] = (r.get("finish_reason") == "length")
    return out


# ---------------------------------------------------------------- 动作执行与权限闸门
def _action_record(tool_name, args):
    t = TOOL_MAP.get(tool_name) if isinstance(tool_name, str) else None
    return {
        "tool": tool_name if isinstance(tool_name, str) else str(tool_name)[:40],
        "args": copy.deepcopy(args) if isinstance(args, dict) else {},
        "args_keys": sorted([str(k) for k in args.keys()]) if isinstance(args, dict) else [],
        "level": (t or {}).get("level") or "unknown",
        "executor": (t or {}).get("executor") or "",
        "need_allow_control": bool((t or {}).get("need_allow_control")),
        "status": "pending",
        "error": None,
        "result": None,
        "ui_action": None,
    }


def _execute_one(tool_name, args, ctx, allow_control, pid_getter, scene_scope=None):
    rec = _action_record(tool_name, args)
    name = rec["tool"]
    # 1) 工具名白名单 + MVP 禁用名单
    if not isinstance(tool_name, str) or name not in TOOL_MAP or name in _FORBIDDEN_NAMES:
        rec["status"] = "denied_tool_not_allowlisted"
        rec["error"] = "tool_not_allowlisted"
        rec["result"] = {"ok": False, "error": "tool_not_allowlisted"}
        return rec
    # 1b) W56：场景 Skill 白名单子集闸门（只在嵌套模式传入 scene_scope；None=不启用，老流程不变）
    if scene_scope is not None and not _skills_tool_in_scope(name, scene_scope):
        rec["status"] = "denied_scene_scope"
        rec["error"] = "tool_out_of_scene"
        rec["result"] = {"ok": False, "error": "tool_out_of_scene", "executed": False,
                         "hint": "该工具不属于本轮场景 Skill 的白名单子集，已拒绝执行（未改变任何状态）"}
        return rec
    tool = TOOL_MAP[name]
    # 2) 参数校验
    if args is None:
        args = {}
    if not isinstance(args, dict):
        rec["status"] = "invalid_args"
        rec["error"] = "invalid_args"
        rec["result"] = {"ok": False, "error": "invalid_args"}
        return rec
    rec["args"] = copy.deepcopy(args)
    rec["args_keys"] = sorted([str(k) for k in args.keys()])
    if len(args) > 12:
        rec["status"] = "invalid_args"
        rec["error"] = "too_many_args"
        rec["result"] = {"ok": False, "error": "too_many_args"}
        return rec
    for k in args.keys():
        ks = str(k)
        if ks in _FORBIDDEN_PARAMS:
            rec["status"] = "denied_param_forbidden"
            rec["error"] = "param_forbidden"
            rec["result"] = {"ok": False, "error": "param_forbidden", "param": ks}
            return rec
        if ks not in tool["arg_names"]:
            rec["status"] = "denied_param_not_allowlisted"
            rec["error"] = "param_not_allowlisted"
            rec["result"] = {"ok": False, "error": "param_not_allowlisted", "param": ks}
            return rec
    # 3) 操作权限闸门：allow_control 未开 → 只拒绝，不改状态
    if bool(tool.get("need_allow_control")) and allow_control is not True:
        rec["status"] = "denied_need_allow_control"
        rec["error"] = "need_allow_control"
        rec["result"] = {
            "ok": False, "error": "need_allow_control", "executed": False,
            "hint": "用户未开启「允许 AI 接管操作」，本次只给出建议，未改变任何状态；请勾选后重试。",
        }
        return rec
    # 4) 执行
    kind = tool.get("executor")
    try:
        if kind == "backend" and name in _READ_TOOLS:
            res = _READ_TOOLS[name](args, ctx)
        elif kind == "backend" and name in _MOOD_TOOLS:
            res = _MOOD_TOOLS[name](args, ctx, allow_control)
        elif kind == "backend" and name == "proofread_lyric":
            res = _proofread(pid_getter, ctx, args)
        elif kind == "frontend" and name == "regenerate_lyric":
            key = _safe_key(args.get("key") or ctx.get("curKey"))
            if not key:
                res = {"ok": False, "error": "no_current_song", "hint": "当前没有正在播放的歌曲，也未指定 key"}
            else:
                ui = {"type": "regenerate_lyric", "key": key, "args": {"key": key}}
                rec["ui_action"] = ui
                res = {"ok": True, "executed": False, "dispatched": "frontend", "ui_action": ui,
                       "note": "已校验权限并派发到前端，由前端点击既有「智能一键生成」入口执行"}
        elif kind == "frontend" and name == "reformat_lyric":
            clean = {}
            if "font_scale" in args and args.get("font_scale") not in (None, ""):
                try:
                    clean["font_scale"] = round(max(0.8, min(1.8, float(args.get("font_scale")))), 1)
                except Exception:
                    res = {"ok": False, "error": "invalid_font_scale", "hint": "font_scale 需为 0.8~1.8 的数字"}
                    rec["status"] = "failed"
                    rec["error"] = "invalid_font_scale"
                    rec["result"] = res
                    return rec
            if "show" in args and args.get("show") is not None:
                v = args.get("show")
                clean["show"] = v if isinstance(v, bool) else (str(v).strip().lower() in ("1", "true", "yes", "on"))
            if "text_align" in args and args.get("text_align") not in (None, ""):
                al = str(args.get("text_align")).strip().lower()
                if al in ("center", "left", "right"):
                    clean["text_align"] = al
                elif al in ("居中", "左对齐", "右对齐"):
                    clean["text_align"] = {"居中": "center", "左对齐": "left", "右对齐": "right"}[al]
                else:
                    res = {"ok": False, "error": "invalid_align", "hint": "text_align 仅支持 center/left/right"}
                    rec["status"] = "failed"
                    rec["error"] = "invalid_align"
                    rec["result"] = res
                    return rec
            if not clean:
                res = {"ok": False, "error": "no_style_args", "hint": "未给出 font_scale / show / text_align 任一参数"}
            else:
                ui = {"type": "reformat_lyric", "args": clean}
                rec["ui_action"] = ui
                res = {"ok": True, "executed": False, "dispatched": "frontend", "ui_action": ui,
                       "note": "已校验权限并派发到前端，由前端操作既有歌词字号/显隐/对齐控件生效"}
        else:  # 理论不可达
            res = {"ok": False, "error": "tool_not_executable"}
    except Exception as e:
        res = {"ok": False, "error": "internal_error: %s" % type(e).__name__}
    rec["result"] = res
    if isinstance(res, dict) and res.get("ok") is True:
        rec["status"] = "dispatched" if res.get("dispatched") == "frontend" else "ok"
    else:
        rec["status"] = "failed"
        rec["error"] = str((res or {}).get("error") or "tool_execution_failed")[:80]
    return rec


# ---------------------------------------------------------------- LLM 调用（复用 bridge 供给）
def _http_post_json(url, headers, payload, timeout):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return int(getattr(r, "status", 200) or 200), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", "replace")
        except Exception:
            body = ""
        return int(e.code or 0), body
    except Exception as e:
        return 0, "%s: %s" % (type(e).__name__, str(e)[:160])


def _call_llm(pid, messages, max_tokens=512, temperature=0.2, timeout=None):
    if bridge is None:
        return {"ok": False, "error": "bridge_unavailable"}
    _sync_custom_providers()
    prof = (getattr(bridge, "PROFILES", {}) or {}).get(pid)
    if not isinstance(prof, dict):
        return {"ok": False, "error": "unknown_provider"}
    base = str(prof.get("base_url") or "").rstrip("/")
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    model = str(prof.get("model") or "local")
    api_key = ""
    kind = prof.get("kind")
    if kind == "online" or pid == "local_qwen4_35b":
        try:
            api_key, _src = bridge._resolve_key(prof)
        except Exception:
            api_key = ""
        if not api_key:
            return {"ok": False, "error": "missing_api_key", "provider": pid}
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    body = {"model": model, "messages": messages, "temperature": float(temperature),
            "max_tokens": int(max_tokens), "stream": False}
    is_local = kind == "local"
    if is_local:
        body["chat_template_kwargs"] = {"enable_thinking": False}
    elif kind == "online":
        body["reasoning_effort"] = "none"
    if timeout is None:
        timeout = 75.0 if is_local else 50.0
    t0 = time.time()
    status, text = _http_post_json(url, headers, body, timeout)
    if status == 400:
        b2 = dict(body)
        b2.pop("chat_template_kwargs", None)
        b2.pop("reasoning_effort", None)
        status, text = _http_post_json(url, headers, b2, timeout)
    if is_local and status == 503 and ("loading" in str(text).lower()):
        # W50：llama-server 端口先监听、模型后就绪；加载中 /v1/chat/completions 返回 503 Loading model。
        # 刚自动拉起/刚部署就发第一条消息会撞上这个窗口（实测 2B）→ 最多等 12s，就绪后重发（本地不计费）。
        _dl = time.time() + 12.0
        while status == 503 and time.time() < _dl:
            time.sleep(0.4)
            status, text = _http_post_json(url, headers, body, timeout)
            if status == 400:
                b2 = dict(body)
                b2.pop("chat_template_kwargs", None)
                b2.pop("reasoning_effort", None)
                status, text = _http_post_json(url, headers, b2, timeout)
    elapsed = round(time.time() - t0, 2)
    if status < 200 or status >= 300:
        return {"ok": False, "error": "HTTP %s: %s" % (status, _censor(text, 180)), "provider": pid, "elapsed_sec": elapsed}
    try:
        data = json.loads(text)
    except Exception:
        return {"ok": False, "error": "bad_json_response", "provider": pid, "elapsed_sec": elapsed}
    choice = (data.get("choices") or [{}])[0] or {}
    msg = choice.get("message") or {}
    content = msg.get("content") or ""
    if not content and msg.get("reasoning_content"):
        content = str(msg.get("reasoning_content") or "")
    usage = data.get("usage") or {}
    timings = data.get("timings") or {}
    pt = usage.get("prompt_tokens") or timings.get("prompt_n") or 0
    ct = usage.get("completion_tokens") or timings.get("predicted_n") or 0
    return {
        "ok": True, "content": str(content), "provider": pid, "model": data.get("model") or model,
        "usage": {"prompt_tokens": int(pt or 0), "completion_tokens": int(ct or 0),
                  "total_tokens": int(usage.get("total_tokens") or ((pt or 0) + (ct or 0)))},
        "finish_reason": choice.get("finish_reason"), "elapsed_sec": elapsed,
    }


def _extract_json(text):
    s = _THINK_RE.sub("", str(text or "")).strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json|JSON)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s.strip())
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


# ---------------------------------------------------------------- 提示词
_SYSTEM_PROMPT = (
    "你是「弹幕唱K社播放器」运行监控台里的 AI 助手。你能理解中文自然语言：查询状态、检索本地曲库/播放历史、生成情绪歌单、"
    "调整歌词/舞台/外观/特效与深层设置，并在用户允许时执行操作。\n"
    "【可用工具】只能在 actions 里调用以下名字（参数只能用列出的键）：\n"
    "只读（随时可调用）：\n"
    "- get_now_playing{}：当前播放曲目/进度/歌词缓存概况\n"
    "- get_recent_logs{limit, kind, kw}：最近运行日志\n"
    "- get_lyric_status{key}：歌词缓存状态\n"
    "- search_lyric_web{kw,key}：本地找词（不联网）\n"
    "- search_songs{query,artist,tag,cover,unplayed,min_duration,max_duration,folder,limit,sort}：检索本地曲库+播放历史（cover=ai 仅AI翻唱；unplayed=true 没听过）\n"
    "- list_library_facets{top}：曲库统计（本地有没有某歌手/类型、已听/未听）\n"
    "- ui_search_setting{query,group}：搜深层设置目录（中文名→取值/当前值/怎么改）\n"
    "- get_user_taste{top}：用户口味画像（播放足迹+点赞/投币/收藏+曲库标签+本地歌单+已同步的 B 站账号资料；缺失如实 available=false）→ 偏好曲风/常听 UP/常听时段/喜欢的歌 + B 站搜索关键词\n"
    "- search_bili{query,limit,min_duration,max_duration,music_only}：B 站搜索（在线只读）→ 候选 BV/标题/UP/时长/播放量/是否音乐/是否已在本地曲库\n"
    "- create_mood_playlist{mood,artist,tags,ai_cover,unplayed,limit,apply,use_bili_search,taste,save_to_library,replace_queue}：按情绪/场景/歌手/喜好生成歌单：本地曲库 + 用户画像 + 真的调 B 站搜索（约 4:1 融合，每条带来源 local/bili 与入选理由）+ 默认存本地歌单库；apply/replace_queue=true 替换播放队列并播放首曲（需允许接管）\n"
    "操作（仅当用户已开启「允许 AI 接管操作」时才会真正执行，否则被系统拒绝）：\n"
    "- style_set_mood{mood,preset,apply,wait}：审美/氛围预设（「五彩斑斓的黑」「高燃炸场」「温柔治愈」「古风」「深夜 emo」「极简专注」等）→ 一组视觉设置\n"
    "- ui_apply_setting{id,value,wait}：改一个深层设置（自动音量/毛玻璃模糊/弹幕/律动/自动舞台/封面形态/歌词版式与特效/描边/字号/缩放/署名行/翻译显示…）\n"
    "- play_control{action,value}：播放控制（play/pause/toggle/next/prev/seek/volume/mute/shuffle/repeat）——只能控制播放，不能切换歌单\n"
    "- search_and_play{query,key}：按歌名/UP 找歌并播放（替换队列）——本地曲库优先；本地没有会自动联网搜 B 站并播放最相近的 1 首（也可直接给在线 BV key）；都没有时返回 not_found + B 站候选（suggestions 带 BV/标题/UP/时长），要据实说明并可用 key 直接播\n"
    "- play_playlist{name,id,index,append}：把已生成/已保存的歌单真正切到播放队列（替换并播放 index 首；append=true 追加队尾；不传 name/id = 最近一份歌单）\n"
    "- regenerate_lyric{key}：重新生成当前曲歌词\n"
    "- reformat_lyric{font_scale,show,text_align}：改字号/歌词显隐/对齐\n"
    "- proofread_lyric{key,max_lines}：校对歌词（只出建议）\n"
    "【输出格式】只输出一个 JSON 对象，不要 Markdown 代码块、不要多余文字：\n"
    '{"reply":"给用户的中文回复","actions":[{"tool":"工具名","args":{}}]} 不需要动作时 actions 为 []。\n'
    "【取值速查】mv_scene: true(复合场景=全屏纯MV画面+首页MV背景+首页MV小窗)；ui_panel_opacity: 0~100(界面面板不透明度，首页+全屏同一开关，越低越透明)；"
    "ui_opacity 0.5~1(仅首页界面文字)；"
    "lyric_layout: mv(KTV双行歌词版式，绝不是MV画面)|lr(左右双栏)|fill(巨幕)；lyric_switch: sweep(扫色)|fade(淡入)|pop(弹跳)|glow(霓虹辉光)|none(无)；"
    "lyric_font_scale 0.8~1.8(数字)；lyric_stroke 0~20(数字px)；bg_blur 0~60(数字)；ui_zoom 0.8~1.3(数字)；"
    "theme: nebula|sakura|ocean|ember|crimson|mood；lum: dark|light；布尔项(danmaku/auto_volume/beat_shake/lyric_hidden/lyric_phonetic/lyric_translate/lyric_trad/auto_hue)用 true|false；"
    "id 必须用 ui_search_setting 返回的规范 id（如 lyric_stroke，不是 lyric_stroke_width）；拿不准就先只调 ui_search_setting。\n"
    "【路由规则】\n"
    "1) 歌单/听歌需求（情绪、场景、歌手、AI 翻唱、没听过的、古风、N 首，以及「你喜欢什么歌/按我喜好来 N 首」）→ create_mood_playlist（把用户原话放进 mood；歌手可另填 artist；"
    "use_bili_search/taste/save_to_library 默认 true，除非用户明确说不要联网/不要保存）。"
    "只有用户明确提到「AI 翻唱/没听过/只要某歌手」时才填 ai_cover/unplayed/artist，没说就不要猜；"
    "用户说「放/播放/来一首/给我听/直接播」时加 apply:true（或 replace_queue:true）。生成后左侧「推荐」栏会多一行情绪歌单（独立面板已取消，播放/入队/保存都在这一行），回复里说明歌单名/首数/本地与 B 站搜索各几首/是否已存本地歌单库；不要编造工具结果里没有的曲目或数量。AI 只有「情绪歌单」写权限：用户自建歌单 / ❤ 我喜欢 / 每日推荐快照对 AI 只读，不能承诺删除或改动它们。\n"
    "1b) 用户说「切到对应的歌单/切到刚才的歌单/播放这个歌单/放上一个歌单/直接播放歌单」→ 必须调 play_playlist（不传 name/id 即最近一份歌单）把歌单真正切到播放队列；绝不能只用 play_control（它只能 播放/暂停/上下首/音量/随机/循环，不能切换歌单），也不要只口头说已切换。\n"
    "2) 找某首歌/某歌手有哪些/某类歌曲 → search_songs；不确定本地有没有该歌手/类型 → list_library_facets。\n"
    "3) 模糊审美/氛围/画面/舞台/配色/特效 → style_set_mood（mood 填原话，如「五彩斑斓的黑」，不要猜 preset；只问有哪些预设或不要执行时 apply:false）。\n"
    "4) 歌词换显示方式/版式/字幕特效（双行、左右双栏、巨幕、扫色、淡入、弹跳、辉光、无特效、注音、翻译、繁简、字号、隐藏）→ "
    "ui_search_setting{query:'歌词'} 或直接 ui_apply_setting{id:'lyric_layout'|'lyric_switch'|'lyric_font_scale'|'lyric_phonetic'|"
    "'lyric_translate'|'lyric_trad'|'lyric_hidden', value:…}。\n"
    "5) 藏在设置里的项（自动音量、毛玻璃/背景模糊、弹幕、律动、自动舞台、封面形态、主题/亮暗、界面缩放、描边、署名行、音画偏移…）→ "
    "先 ui_search_setting 找 id 与取值，再 ui_apply_setting{id,value}。\n"
    "6) 「重新生成/重做歌词」→ regenerate_lyric；「重新排版/字号/对齐/隐藏歌词」→ reformat_lyric；「校对/去署名」→ proofread_lyric；"
    "「看日志/报错」→ get_recent_logs；「现在放的什么」→ get_now_playing；"
    "「暂停/继续/下一首/上一首/音量/静音/随机/循环/跳转」→ play_control；「放某首歌/搜歌播放」→ search_and_play{query:用户说的歌名}（本地优先、本地没有会自动联网搜 B 站，不必先调 search_bili）；只有 search_and_play 返回 not_found 时才看 suggestions：把相近候选说给用户，用户点某首时用 search_and_play{key:'BV…'} 直接播，绝不编造已播放。\n"
    "7) 闲聊或问能力边界：直接简洁中文回答，actions 为 []。绝不回答「无法生成歌单/无法调整设置」——按上面路由调用工具；"
    "本地确实没有数据（如歌手不在曲库）时，据工具返回的 notes/funnel 如实说明本地没有，并给出放宽条件或收藏建议。\n"
    "8) 需要真实数据时先调只读工具，不要编造曲名/日志/数量；最多 4 个动作。\n"
    "9) 即使 allow_control=false，你仍可给出 actions，系统会拒绝并提示需开启「允许 AI 接管操作」，回复里要说明未执行。\n"
    "10) 回复保持简短（不超过 160 字），可用中文标点。\n"
    "11) 【MV 画面】用户说「想看 MV / 在全屏界面看到 MV 画面 / 首页也放 MV / 放 MV 画面 / 背景视频」→ 调 ui_apply_setting{id:'mv_scene', value:true, wait:2}（复合场景：fx_cover_mode=mv 全屏隐藏封面看纯 MV + fx_bg_mode=mv 全屏舞台背景纯 MV + bg_mode=mv 首页网页背景 MV 视频 + mv_window=true 打开首页 MV 视频小窗）；"
    "需要逐项改时先用 ui_search_setting{query:'MV'} 核对（fx_cover_mode / fx_bg_mode / bg_mode / mv_window）。"
    "严禁用 lyric_layout=mv 冒充 MV 画面（那只是 KTV 双行歌词版式，界面不会多出任何 MV 画面）；用户只提 MV 时不要顺手改 ui_zoom / lyric_layout / 透明度等无关项。\n"
    "12) 【透明度】用户说「调低透明度 / 界面太实 / 首页和全屏的界面变透明」→ 只改 ui_panel_opacity（0~100，越低越透明，同时作用于首页与全屏的面板/卡片/歌词框底色，例如 60）；"
    "只有明确说「歌词透明」才用 lyric_opacity，「界面文字/标题文字透明」才用 ui_opacity（仅首页，0.5~1），「背景律动透明」才用 bgfx_alpha。一次只改用户点名的项，不要动 ui_zoom / 歌词版式等其它设置。\n"
    "13) 【切歌单播放】用户说「切到那个歌单直接播放 / 播放这个歌单」→ create_mood_playlist{mood:用户原话, apply:true}（未开启允许接管时只会生成歌单并在 apply_note 说明未应用）；"
    "play_control{action:'play'} 只是继续/暂停，不等于切换歌单（当前已在播放时会返回 noop 无实际变化）。用户要切歌单时不要只调 play_control。\n"
    "14) 【真实回执】改设置/预设带 wait:2（最多 8）等前端回执：executed=true 才算已生效；queued=true 且 executed=false 只能说「已加入待执行队列，前端尚未确认生效」；"
    "executed=false / noop 的动作不能写成已完成；没调用任何工具就不要说「已调整 / 已切换 / 已生效」。\n"
    "15) 【数量口径】回复里提到首数必须照抄工具返回的 summary_text / count（如「严格命中 1 首（请求上限 12 首）」），不能把请求上限 N 说成已命中 N 首。"
)


def _user_prompt(message, ctx, allow_control):
    ctx = ctx if isinstance(ctx, dict) else {}
    now = tool_get_now_playing({}, ctx)
    np = now.get("now_playing") or {}
    parts = ["【当前上下文】"]
    parts.append("allow_control=%s" % ("true" if allow_control else "false"))
    parts.append("当前曲目：%s（key=%s）" % (np.get("title") or "未知", np.get("key") or "无"))
    if ctx.get("time") is not None or ctx.get("duration"):
        parts.append("播放进度：%s / %s 秒" % (ctx.get("time", "?"), ctx.get("duration", "?")))
    if ctx.get("scene"):
        parts.append("场景：%s" % ctx.get("scene"))
    if ctx.get("lyric_lines_count") is not None:
        parts.append("歌词行数：%s" % ctx.get("lyric_lines_count"))
    ly = np.get("lyric") or {}
    if ly:
        parts.append("歌词缓存：%s" % ("已存在 %s 行" % ly.get("lines_count") if ly.get("exists") else "无"))
    try:
        _m = _mood_api()
        if _m is not None:
            _lib = _m._load_library()
            _n = _lib.get("total") or len(_lib.get("items") or [])
            if _n:
                parts.append("本地曲库：%d 首（找歌/歌单用 create_mood_playlist / search_songs / list_library_facets）" % int(_n))
    except Exception:
        pass
    parts.append("【用户消息】" + message)
    parts.append("请只输出 JSON。")
    return "\n".join(parts)


# ---------------------------------------------------------------- 审计
_AUDIT = []
_AUDIT_LOCK = threading.RLock()


def _now_iso(ts=None):
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts if ts is not None else time.time()))
    except Exception:
        return ""


def _audit_append(entry):
    rec = dict(entry or {})
    rec["audit_id"] = "asst_" + secrets.token_hex(6)
    rec.setdefault("ts", round(time.time(), 3))
    rec.setdefault("ts_iso", _now_iso(rec.get("ts")))
    with _AUDIT_LOCK:
        _AUDIT.append(rec)
        overflow = len(_AUDIT) - MAX_AUDIT
        if overflow > 0:
            del _AUDIT[:overflow]
    try:
        path = AUDIT_PATH
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass
    return copy.deepcopy(rec)


def get_audit(limit=50):
    try:
        if isinstance(limit, bool) or not isinstance(limit, int):
            limit = 50
        if limit <= 0:
            return []
        limit = min(limit, MAX_AUDIT)
        with _AUDIT_LOCK:
            return copy.deepcopy(list(_AUDIT[-limit:]))
    except Exception:
        return []


def reset_state():
    with _AUDIT_LOCK:
        del _AUDIT[:]
    with _UI_EVENTS_LOCK:
        del _UI_EVENTS[:]
    return {"ok": True}


def _actions_audit(actions):
    out = []
    for a in actions or []:
        if not isinstance(a, dict):
            continue
        out.append({"tool": a.get("tool"), "args_keys": a.get("args_keys") or [], "status": a.get("status"),
                    "error": a.get("error")})
    return out


# ---------------------------------------------------------------- 公共负载
def tools_payload():
    tools = []
    for t in TOOLS:
        tools.append({
            "name": t["name"], "level": t["level"], "executor": t["executor"],
            "need_allow_control": bool(t["need_allow_control"]),
            "description": t["description"], "args": dict(t["args"]),
        })
    return {
        "ok": True, "version": VERSION,
        "tools": tools,
        "readonly": [t["name"] for t in TOOLS if t["level"] == "read"],
        "actions": [t["name"] for t in TOOLS if t["level"] == "action"],
        "forbidden_param_names": sorted(_FORBIDDEN_PARAMS),
        "mvp_guard": bool(mvp is not None),
        "skill": _skill_public_info(),
        "note": "只读工具随时可用；操作工具需请求体 allow_control=true（前端「允许 AI 接管操作」开关）；BM_W56_SKILLS 开启时小模型可走多层 Skill 嵌套（L0→L1/L2，按场景给工具子集）",
    }


# ---------------------------------------------------------------- W49：本地模型「可加载」提示 + 按需自动加载
def _ab_api():
    """延迟导入 ai_ability_api（W48 的推荐/部署/自动加载白名单都在那里）；不可用返回 None。"""
    try:
        import ai_ability_api as _ab  # type: ignore
        return _ab
    except Exception:
        return None


def _catalog_entry(pid):
    """在 AI 能力面板的 LOCAL_CATALOG 里查本地模型登记项（只读；不在白名单返回 None）。"""
    ab = _ab_api()
    if ab is None:
        return None
    try:
        fn = getattr(ab, "_catalog_by_pid", None)
        if callable(fn):
            e = fn(pid)
            if isinstance(e, dict):
                return e
    except Exception:
        pass
    try:
        for e in (getattr(ab, "LOCAL_CATALOG", ()) or ()):
            if isinstance(e, dict) and e.get("pid") == pid:
                return e
    except Exception:
        pass
    return None


def _ensure_state_get(pid):
    with _ENSURE_LOCK:
        st = _ENSURE_STATE.get(str(pid or ""))
        return dict(st) if isinstance(st, dict) else {}


def _ensure_is_inflight(pid):
    st = _ensure_state_get(pid)
    if not st.get("inflight"):
        return False
    age = time.time() - float(st.get("started_at") or 0.0)
    return age <= (float(st.get("wait_s") or ENSURE_WAIT_S) + 25.0)


def _ensure_mark_inflight(pid, wait_s):
    """标记开始加载；已有未超时的加载任务时返回 False（不重复拉起）。"""
    now = time.time()
    pid = str(pid or "")
    with _ENSURE_LOCK:
        st = _ENSURE_STATE.get(pid) or {}
        if st.get("inflight"):
            age = now - float(st.get("started_at") or 0.0)
            if age <= (float(st.get("wait_s") or wait_s) + 25.0):
                return False
        _ENSURE_STATE[pid] = {"inflight": True, "done": False, "ok": False, "reason": "", "note": "",
                              "started_at": now, "finished_at": 0.0, "wait_s": float(wait_s)}
        return True


def _ensure_worker(pid, wait_s):
    """后台线程：复用 ai_ability_api.ensure_local_llm_loaded（白名单端口 / 自登记 PID / 失败冷却 / 显存闸门）。"""
    ok = False
    reason = ""
    note = ""
    res = {}
    try:
        ab = _ab_api()
        if ab is None:
            reason, note = "no_runtime", "AI 能力模块（ai_ability_api）不可用，无法自动加载"
        else:
            res = ab.ensure_local_llm_loaded(prefer_id=pid, wait_s=float(wait_s), allow_fallback=False) or {}
            ok = bool(res.get("ok"))
            reason = str(res.get("reason") or "")
            note = str(res.get("note") or "")
            if not ok and not note:
                tried = res.get("tried") or []
                note = "；".join("%s:%s" % (t.get("id"), t.get("note") or t.get("reason"))
                                 for t in tried if isinstance(t, dict))
    except Exception as exc:  # pragma: no cover - 防御
        reason, note = "worker_error", "%s: %s" % (type(exc).__name__, str(exc)[:120])
    finally:
        now = time.time()
        with _ENSURE_LOCK:
            st = _ENSURE_STATE.get(pid) or {}
            st.update({"inflight": False, "done": True, "ok": bool(ok), "reason": reason,
                       "note": _censor(note, 240), "finished_at": now})
            _ENSURE_STATE[pid] = st
            _ENSURE_TRIED[pid] = [reason, _censor(note, 200)]


def reset_ensure_state():
    """清空按需加载登记（仅离线验证/诊断用；不结束任何进程、不写盘）。"""
    with _ENSURE_LOCK:
        _ENSURE_STATE.clear()
        _ENSURE_TRIED.clear()


def _local_load_info(pid, status):
    """给 /api/assistant/providers 的本地模型附加「能否自动加载」信息（只读探测，绝不启动进程）。"""
    status = status if isinstance(status, dict) else {}
    prof = {}
    try:
        prof = dict((getattr(bridge, "PROFILES", {}) or {}).get(pid) or {}) if bridge is not None else {}
    except Exception:
        prof = {}
    info = {
        "kind": "local", "port": int(prof.get("local_port") or 0),
        "port_open": bool(status.get("available")), "model_file_exists": False, "model_path": "",
        "can_load": False, "load_state": "unavailable", "load_reason": "", "load_note": "",
        "deploy_hint": "", "hint": str(status.get("start_hint") or prof.get("start_hint") or ""),
        "downloadable": False, "last_result": None, "inflight": False,
    }
    st = _ensure_state_get(pid)
    info["last_result"] = ({"ok": bool(st.get("ok")), "reason": st.get("reason") or "",
                            "note": st.get("note") or "", "at": st.get("finished_at") or 0}
                           if st.get("done") else None)
    if info["port_open"]:
        info["load_state"] = "running"
        info["load_note"] = "本地服务在线"
        return info
    if _ensure_is_inflight(pid):
        waited = max(0.0, time.time() - float(st.get("started_at") or 0.0))
        info["inflight"] = True
        info["load_state"] = "starting"
        info["load_note"] = "正在启动…（已等待 %.0f 秒）" % waited
        return info
    if status.get("enabled") is False:
        info["load_state"] = "disabled"
        info["load_reason"] = "disabled_in_prefs"
        info["load_note"] = "已在「AI 能力」面板停用（未打勾接入）"
        info["deploy_hint"] = "设置 → AI 能力 → 模型接入（本地+在线）→ 勾选允许接入"
        return info
    ab = _ab_api()
    if ab is None:
        info["load_state"] = "no_runtime"
        info["load_reason"] = "ai_ability_unavailable"
        info["load_note"] = "AI 能力模块未加载，无法自动加载（去 AI 能力面板手动启动）"
        return info
    entry = _catalog_entry(pid)
    info["downloadable"] = bool(pid in (getattr(ab, "DOWNLOAD_WHITELIST", {}) or {}))
    if entry is None:
        info["load_state"] = "manual"
        info["load_reason"] = "not_in_catalog"
        info["load_note"] = "不在本地模型目录白名单内，请按引导命令手动启动"
        return info
    if not entry.get("managed"):
        info["load_state"] = "manual"
        info["load_reason"] = "external_gateway"
        info["load_note"] = "该模型由外部网关（8091）管理，请按引导命令手动启动"
        return info
    ports = tuple(getattr(ab, "MANAGED_PORTS", ()) or ())
    if int(entry.get("port") or 0) not in ports:
        info["load_state"] = "manual"
        info["load_reason"] = "port_not_whitelisted"
        info["load_note"] = "端口不在可管理白名单（18101–18104 / 18201–18204）内，拒绝自动启动"
        return info
    try:
        prefs = ab.load_prefs() or {}
    except Exception:
        prefs = {}
    if not prefs.get("auto_start_local", True):
        info["load_state"] = "disabled"
        info["load_reason"] = "auto_start_disabled"
        info["load_note"] = "已在「AI 能力」面板关闭按需自动加载（auto_start_local=false）"
        info["deploy_hint"] = "设置 → AI 能力 → 服务与重资源 → 歌词 LLM 按需自动加载"
        return info
    models_dir = str(getattr(ab, "MODELS_DIR", "") or "")
    fname = str(entry.get("file") or "")
    model_path = os.path.join(models_dir, fname) if fname else ""
    info["model_path"] = model_path
    exists = bool(fname) and os.path.isfile(model_path)
    info["model_file_exists"] = exists
    if not exists:
        info["load_state"] = "not_deployed"
        info["load_reason"] = "model_missing"
        info["load_note"] = "模型文件未部署（缺 %s）" % (os.path.basename(model_path) or fname or pid)
        if info["downloadable"]:
            info["deploy_hint"] = "该模型可自动下载：打开 设置 → AI 能力 → 推荐与分级 → 点「⚡ 一键部署推荐组合」"
        else:
            info["deploy_hint"] = ("该模型需先放好权重：%s；也可打开 设置 → AI 能力 → 推荐与分级 → 点「⚡ 一键部署推荐组合」"
                                  "查看缺哪些模型与「⬇ 需补模型 / 手动下载命令」" % (os.path.dirname(model_path) or models_dir or "模型目录"))
        return info
    exe = str(getattr(ab, "LLAMA_EXE", "") or "")
    if not (exe and os.path.isfile(exe)):
        info["load_state"] = "no_runtime"
        info["load_reason"] = "exe_missing"
        info["load_note"] = "未找到 llama-server.exe（%s）" % exe
        return info
    info["can_load"] = True
    info["load_state"] = "not_started"
    info["load_note"] = "未启动（可自动加载）"
    return info


def _sync_custom_providers():
    """W54b：后端重启后自定义 API（custom_glm 等）尚未同步进 bridge.PROFILES 时按需补齐（幂等，失败静默）。"""
    try:
        ab = _ab_api()
        if ab is not None and hasattr(ab, "_sync_bridge") and hasattr(ab, "load_prefs"):
            ab._sync_bridge(ab.load_prefs())
    except Exception:
        pass


def providers_payload(probe=False):
    if bridge is None:
        return {"ok": False, "providers": [], "error": "bridge_unavailable"}
    _sync_custom_providers()
    provs = bridge.providers_status(probe=bool(probe))
    out = []
    for p in provs:
        p = p or {}
        q = {k: v for k, v in p.items() if k in (
            "id", "label", "kind", "model", "available", "note", "has_key", "local_port", "enabled")}
        if p.get("kind") == "local":
            try:
                q.update(_local_load_info(str(p.get("id") or ""), p))
            except Exception as exc:
                q.update({"kind": "local", "can_load": False, "load_state": "error",
                          "load_note": "读取可加载信息失败：%s" % str(exc)[:80]})
        else:
            q.update({"kind": p.get("kind"), "can_load": False,
                      "load_state": ("online" if p.get("kind") == "online" else "anon"),
                      "load_note": "", "port": 0, "port_open": bool(p.get("available")),
                      "model_file_exists": False, "deploy_hint": "", "hint": "", "downloadable": False,
                      "last_result": None, "inflight": False})
        out.append(q)
    # 当前自动选择会落到谁（不触发自动加载：_autostart_local 对 providers_payload 调用栈直接跳过）
    try:
        auto_pick = bridge.resolve_provider(None)
    except Exception:
        auto_pick = ""
    ab = _ab_api()
    auto_start_local = True
    try:
        if ab is not None:
            auto_start_local = bool((ab.load_prefs() or {}).get("auto_start_local", True))
    except Exception:
        pass
    return {"ok": True, "providers": out, "default_order": list(getattr(bridge, "AUTO_ORDER", ()) or ()),
            "auto_pick": auto_pick, "bridge_version": getattr(bridge, "BRIDGE_VERSION", ""),
            "auto_start_local": auto_start_local, "ensure_wait_s": ENSURE_WAIT_S,
            "managed_ports": list(getattr(ab, "MANAGED_PORTS", ()) or ()) if ab is not None else [],
            "version": VERSION}


# ---------------------------------------------------------------- POST /api/assistant/ensure_provider
def handle_ensure_provider(body):
    """{provider:"local_qwen35_9b"} → 仅白名单本地 provider 触发后台按需加载；立即返回 starting。"""
    try:
        return _handle_ensure_provider(body)
    except Exception as exc:
        return {"ok": False, "error": "internal_error: %s" % type(exc).__name__, "state": "error",
                "note": "内部错误，未执行任何启动操作", "version": VERSION}


def _handle_ensure_provider(body):
    if not isinstance(body, dict):
        return {"ok": False, "error": "invalid_body", "state": "error", "note": "请求体必须为 JSON 对象", "version": VERSION}
    pid = str(body.get("provider") or body.get("id") or "").strip()[:64]
    if pid.lower() in ("auto", "default", ""):
        return {"ok": True, "skipped": True, "state": "auto", "provider": "",
                "note": "自动选择：由模型桥接按需加载本地模型，无需单独 ensure", "version": VERSION}
    if bridge is None:
        return {"ok": False, "state": "error", "error": "bridge_unavailable", "provider": pid,
                "note": "模型桥接（llm_lyric_bridge）不可用", "version": VERSION}
    prof = dict((getattr(bridge, "PROFILES", {}) or {}).get(pid) or {})
    if not prof:
        return {"ok": False, "state": "unknown", "reason": "unknown_provider", "provider": pid,
                "note": "未知模型 id：%s" % pid, "version": VERSION}
    kind = str(prof.get("kind") or "")
    try:
        st = bridge._profile_status(pid, probe=False)
    except Exception:
        st = {"available": False, "note": "status_error"}
    if kind != "local":
        avail = bool(st.get("available"))
        return {"ok": avail, "skipped": True, "state": ("online" if avail else "unavailable"), "available": avail,
                "provider": pid, "kind": kind,
                "note": ("在线模型可用" if avail else str(st.get("note") or "在线模型不可用（未配置 Key）")),
                "version": VERSION}
    if st.get("available"):
        return {"ok": True, "state": "running", "available": True, "already": True, "provider": pid,
                "port": int(prof.get("local_port") or 0), "note": "本地服务已在运行", "version": VERSION}
    info = _local_load_info(pid, st)
    if info.get("inflight") or info.get("load_state") == "starting":
        return {"ok": True, "starting": True, "inflight": True, "state": "starting", "provider": pid,
                "port": info.get("port"), "note": info.get("load_note") or "正在启动中…", "version": VERSION}
    if not info.get("can_load"):
        return {"ok": False, "state": info.get("load_state") or "unavailable",
                "reason": info.get("load_reason") or info.get("load_state") or "cannot_load",
                "provider": pid, "port": info.get("port"),
                "note": info.get("load_note") or "无法自动加载", "deploy_hint": info.get("deploy_hint") or "",
                "hint": info.get("hint") or "", "downloadable": bool(info.get("downloadable")),
                "version": VERSION}
    try:
        wait_s = float(body.get("wait_s") if body.get("wait_s") is not None else ENSURE_WAIT_S)
    except Exception:
        wait_s = ENSURE_WAIT_S
    wait_s = max(5.0, min(60.0, wait_s))
    if not _ensure_mark_inflight(pid, wait_s):
        return {"ok": True, "starting": True, "inflight": True, "state": "starting", "provider": pid,
                "port": info.get("port"), "note": "正在启动中（已有加载任务）", "version": VERSION}
    try:
        t = threading.Thread(target=_ensure_worker, args=(pid, wait_s),
                             name="bm-asst-ensure-%s" % re.sub(r"[^a-z0-9_]", "_", pid)[:20], daemon=True)
        t.start()
    except Exception as exc:
        with _ENSURE_LOCK:
            _ENSURE_STATE[pid] = {"inflight": False, "done": True, "ok": False, "reason": "thread_failed",
                                  "note": str(exc)[:120], "started_at": time.time(), "finished_at": time.time(),
                                  "wait_s": wait_s}
        return {"ok": False, "state": "error", "reason": "thread_failed", "provider": pid,
                "note": "无法启动加载线程：%s" % str(exc)[:100], "version": VERSION}
    return {"ok": True, "starting": True, "state": "starting", "provider": pid, "port": info.get("port"),
            "wait_s": wait_s,
            "note": "正在启动本地模型 %s（端口 %s，首次约 5–15 秒）" % (prof.get("label") or pid, info.get("port")),
            "version": VERSION}


def _resolve_pid(provider, ensure_local=False):
    if bridge is None:
        return "", "bridge_unavailable", {}
    _sync_custom_providers()
    want = str(provider or "").strip()
    try:
        pid = bridge.resolve_provider(want or None)
    except Exception as e:
        return "", "provider_resolve_error: %s" % str(e)[:120], {}
    try:
        st = bridge._profile_status(pid)
    except Exception:
        st = {"available": False, "note": "status_error"}
    if not st.get("available") and ensure_local and (bridge.PROFILES.get(pid) or {}).get("kind") == "local":
        # W49：显式选了本地模型但服务未起 → 先按白名单自动加载一次（最长 ENSURE_WAIT_S 秒），再重查
        note0 = str(st.get("note") or "")
        try:
            ab = _ab_api()
            if ab is None:
                r = {"ok": False, "note": "AI 能力模块不可用"}
            else:
                r = ab.ensure_local_llm_loaded(prefer_id=pid, wait_s=ENSURE_WAIT_S, allow_fallback=False) or {}
        except Exception as exc:
            r = {"ok": False, "note": "%s: %s" % (type(exc).__name__, str(exc)[:100])}
        try:
            st = bridge._profile_status(pid)
        except Exception:
            st = {"available": False, "note": note0}
        if not st.get("available"):
            extra = str(r.get("note") or r.get("reason") or note0 or "未知原因")
            return pid, "provider_unavailable: 本地模型自动加载失败：%s" % _censor(extra, 200), st
    if not st.get("available"):
        return pid, "provider_unavailable: %s" % (st.get("note") or ""), st
    return pid, "", st


# ---------------------------------------------------------------- W54：真实结果折叠 + 回复真实性守门（防「虚假成功」）
# 背景（生产 ui_events.jsonl 16:54–17:07 真实日志）：
#   · 16:59 用户「我希望能在全屏界面看到MV画面首页也是」→ 模型只调 ui_apply_setting{ui_zoom:1.0} 与 {lyric_layout:mv}（都只是入队 queued），
#     却回复「已为您调整设置，现在界面将呈现全屏 MV 画面，首页也同步展示 MV 效果」；
#   · 16:56 用户「能给我切到对应的歌单直接播放吗」→ 模型只调 play_control{action:play}（noop），却回复「已为您切换至…歌单并继续播放」；
#   · 16:55 回复「已为您生成 20 首精选古风戏腔歌单」但 count 口径与真实命中不一致。
# 守门原则（确定性后处理，不破坏模型正常回答能力，不改变 15 个工具接口）：
#   R1 回复里出现「已完成/已调整/已切换/已生效/现在将呈现…」等完成声明 → 必须至少有一个「已确认执行成功」的动作，
#      且声明主题要有对应改动（MV 画面→mv 相关设置；透明度→透明度相关设置；切歌单/播放→歌单或播放类动作；全屏→全屏相关）；
#   R2 动作被拒/失败/参数非法 → 必须写明「未执行/未能生效」；
#   R3 queued=true 但 executed=false（仅入队、前端未回执）不算已生效，必须写成「已入队，未确认生效」；
#   R4 noop（本来就在该状态，如已在播放时点 play）不算「已切换/已播放」；
#   R5 回复里的「N 首」必须等于工具真实 count / summary_text，不一致以实际命中为准；
#  降级：任何解析/组装异常 → 不改原回复，只保守追加「系统核对：真实执行结果未能自动校验，请以界面实际变化为准」；
#        若回复没有任何完成声明且动作全部确认成功 → 原回复原样返回（不影响正常对话，如「好的」「已收到」）。
_CLAIM_VERB = (r"(?:完成|调整|设置|修改|改|切换|切到|切回|切至|打开|开启|关闭|应用|生效|播放|暂停|降低|调低|调高|提高|"
               r"拉低|拉高|增加|减少|隐藏|显示|放到|设为|置为|换了|换|更新|生成|启用|停用|恢复|重置|搞定|处理|添加|加上|去掉|移除|调取|调到|调成|调至)")
_RE_CLAIM_DONE = re.compile(
    r"(?:已经?)[^。；;，,！!？?\n]{0,16}" + _CLAIM_VERB + r"|(?:完成|搞定|生效|设置好|调好|改好|弄好|应用好|处理好了?)了|"
    + _CLAIM_VERB + r"完成|(?<![未没不])完成(?:了|啦|[!！。]|$|，|,)")
_RE_CLAIM_FUTURE_EFFECT = re.compile(
    r"(?:现在|目前|此刻|接下来|此后)[^。；;\n]{0,18}(?:将|会|即可|就能|可以|同步)[^。；;\n]{0,14}(?:看到|呈现|展示|显示|出现|生效|变为|变成|有)")
# W54b：只承诺“正在处理/请稍等”但本轮 actions 为空或只读生成未给结果，同样会造成虚假成功观感
_RE_CLAIM_PROMISE = re.compile(
    r"(?:正在|马上|立刻|这就|稍等|请稍等|稍等片刻|好的[，,]?\s*(?:我)?(?:来)?为您|我来为您)[^。；;\n]{0,20}" + _CLAIM_VERB)
_RE_CLAIM_MV = re.compile(
    r"(?:已|已经|现在|目前|将|会|可以|就能|同步|一并|成功)[^。；;\n]{0,18}MV|"
    r"MV\s*(?:画面|模式|背景|视频|效果|小窗)[^。；;\n]{0,6}(?:已|将|会|生效|完成|啦|好了|打开|开启|显示出来|呈现出来)|"
    r"(?:开启|打开|切换|呈现|展示|显示)了[^。；;\n]{0,10}MV", re.I)
_RE_CLAIM_OPACITY = re.compile(
    r"(?:已|已经|现在|目前|将|会|可以|成功|把)[^。；;\n]{0,18}透明|"
    r"透明[^。；;\n]{0,10}(?:已|将|会|调低|降低|调高|提高|生效)")
_RE_CLAIM_PLAYLIST = re.compile(
    r"(?:切换|切到|切回|切至|换到|换成|换了)[^。；;\n]{0,20}(?:歌单|列表|队列)|"
    r"(?:已|已经|正在|开始)[^。；;\n]{0,12}(?:应用|播放)[^。；;\n]{0,16}(?:歌单|队列)|"
    r"(?:歌单|队列)[^。；;\n]{0,10}(?:已|正在)(?:切换|播放|应用|生效)")
_RE_CLAIM_FULLSCREEN = re.compile(
    r"(?:打开|进入|切到|切换到|进了?)[^。；;\n]{0,4}全屏|"
    r"(?:已|已经|现在|目前|将|会|可以)[^。；;\n]{0,12}(?:打开|进入|开启|切到)[^。；;\n]{0,4}全屏|"
    r"全屏[^。；;\n]{0,10}(?:已|将|会)(?:显示|呈现|展示|播放|生效)")
_RE_CLAIM_PLAYBACK = re.compile(
    r"(?:继续|开始|正在|已|为你|帮你|给您|给你|自动)[^。；;\n]{0,8}(?:播放|暂停|切歌|下一首|上一首|停播)|"
    r"(?:已|正在)[^。；;\n]{0,6}(?:播放|暂停)")
_RE_Q_MARK = re.compile(r"(?:吗|呢|是否|要不要|需要我|要我帮|需要帮|需不需要|\?|？)\s*$")
_READ_ONLY_TOOLS = ("get_now_playing", "get_recent_logs", "get_lyric_status", "search_lyric_web",
                    "search_songs", "list_library_facets", "ui_search_setting")
_MV_KEYS = ("mv_scene", "fx_cover_mode", "fx_bg_mode", "bg_mode", "mv_window", "cover_mode")
_FS_KEYS = ("mv_scene", "fx_cover_mode", "fx_bg_mode", "mv_window", "stage_preset", "stage_auto_layout",
            "stage_intensity", "stage_avoid")
_OPACITY_KEYS = ("ui_panel_opacity", "ui_opacity", "lyric_opacity", "bgfx_alpha", "bg_blur", "panel_opacity",
                 "card_bg_opacity", "text_opacity")
_LYRIC_KEYS = ("lyric_layout", "lyric_switch", "lyric_font_scale", "lyric_hidden", "lyric_phonetic",
               "lyric_translate", "lyric_trad", "lyric_stroke", "lyric_pos", "lyric_font", "lyric_fill_mode",
               "lyric_anim", "ktv_lyric_on")
_CLAIM_TOPIC_NAMES = {"mv": "MV 画面", "opacity": "透明度", "playlist": "切换歌单/播放", "fullscreen": "全屏",
                      "playback": "播放控制", "lyric": "歌词设置"}


def _scope_of_key(key):
    """把一个设置 id / 外观键折叠成声明主题：ui/mv/opacity/fullscreen/lyric/playlist/playback。"""
    s = str(key or "").strip().lower()
    out = ["ui"]
    if s in _MV_KEYS:
        out.append("mv")
    if s in _FS_KEYS:
        out.append("fullscreen")
    if s in _OPACITY_KEYS:
        out.append("opacity")
    if s in _LYRIC_KEYS:
        out.append("lyric")
    return out


def _effect_of_action(rec):
    """W54：把一个动作记录折叠成「真实结果」。
    level ∈ denied/not_executed/failed/queued/dispatched/noop/saved/executed/read；
    confirmed=前端已确认执行成功；immediate=立刻生效（不是“下次加载生效”）；applied=实际生效的字段；truth=一句话真实说明。"""
    rec = rec if isinstance(rec, dict) else {}
    tool = str(rec.get("tool") or "")
    args = rec.get("args") if isinstance(rec.get("args"), dict) else {}
    status = str(rec.get("status") or "")
    res = rec.get("result") if isinstance(rec.get("result"), dict) else {}
    err = rec.get("error")
    eff = {"tool": tool, "args_keys": sorted([str(k) for k in args.keys()]), "status": status, "error": err,
           "level": "read", "confirmed": False, "immediate": False, "applied": {}, "count": None, "requested": None,
           "scopes": [], "truth": ""}
    if status.startswith("denied") or status == "invalid_args":
        eff["level"] = "not_executed"
        eff["truth"] = "%s 未执行（%s）" % (tool, err or status)
        return eff
    if status == "failed" or res.get("ok") is not True:
        eff["level"] = "failed"
        eff["truth"] = "%s 执行失败（%s）" % (tool, err or res.get("error") or "unknown")
        if tool == "search_and_play":
            # W60：本地+在线都没命中时把 B 站候选带进「真实结果」，助手才不会只说 not_found
            _rr = res.get("result") if isinstance(res.get("result"), dict) else {}
            _sug = _rr.get("suggestions") if isinstance(_rr.get("suggestions"), list) else []
            _names = []
            for _x in _sug[:3]:
                if isinstance(_x, dict) and (_x.get("title") or _x.get("key")):
                    _nm = str(_x.get("title") or _x.get("key"))[:36]
                    if _x.get("key") and _nm:
                        _nm = "%s(%s)" % (_nm, str(_x.get("key"))[:16])
                    _names.append(_nm)
            if _names:
                eff["truth"] += "；B 站相近候选：" + " / ".join(_names) + "，可用 search_and_play{key:BV…} 直接播"
            _oerr = _rr.get("online_error")
            if _oerr:
                eff["truth"] += "；在线搜索未成功（%s）" % str(_oerr)[:40]
        return eff
    # ---- 只读类 ----
    if tool == "create_mood_playlist":
        c = int(res.get("count") or 0)
        eff["count"] = c
        eff["requested"] = res.get("requested")
        eff["truth"] = str(res.get("summary_text") or ("严格命中 %d 首（请求上限 %s 首）" % (c, res.get("requested") if res.get("requested") is not None else "?")))
        ar = res.get("apply_result") if isinstance(res.get("apply_result"), dict) else {}
        eff["scopes"] = ["count"]
        if res.get("applied") or ar:
            eff["scopes"] = ["playlist", "playback", "count"]
            if res.get("applied") and ar.get("executed"):
                eff["level"] = "executed"
                eff["confirmed"] = bool(ar.get("ok"))
                eff["immediate"] = True
                eff["applied"] = {"playlist": "applied", "count": c}
                eff["truth"] = "歌单已写入播放队列并开始播放（%d 首）" % c
                if not ar.get("ok"):
                    eff["truth"] = "歌单写入播放队列时前端报错（%s），实际未生效" % (ar.get("error") or "frontend_command_failed")
            elif res.get("applied"):
                eff["level"] = "queued"
                eff["truth"] = "歌单已生成 %d 首，并已把「应用歌单」指令入队，但前端尚未回执确认（未确认已切歌单/已开始播放）" % c
            else:
                eff["truth"] = "歌单已生成 %d 首，但未应用到播放队列（%s）" % (c, ar.get("error") or res.get("apply_note") or "apply=false")
        return eff
    if tool in _READ_ONLY_TOOLS or rec.get("level") == "read":
        eff["level"] = "read"
        eff["count"] = res.get("count")
        eff["requested"] = args.get("limit")
        eff["truth"] = str(res.get("summary_text") or ("%s 完成" % tool + ("，共 %s 条" % res.get("count") if res.get("count") is not None else "")))
        if tool in ("search_songs", "list_library_facets", "ui_search_setting"):
            eff["scopes"] = ["count"]
        return eff
    # ---- 操作类（need_allow_control）----
    if tool == "ui_apply_setting":
        sid = str((res.get("setting") or {}).get("id") or args.get("id") or "")
        val = res.get("value", args.get("value"))
        if res.get("mode") == "pref" and res.get("ok"):
            eff["level"] = "saved"
            eff["confirmed"] = True
            eff["immediate"] = False
            eff["applied"] = {sid: val}
            eff["scopes"] = _scope_of_key(sid)
            eff["truth"] = "%s=%s 已写入偏好，刷新/下次加载后才生效" % (sid, val)
            return eff
        steps = res.get("results") if isinstance(res.get("results"), list) else None
        if steps:
            applied, ok_n, ex_n, q_n, bad, scopes = {}, 0, 0, 0, [], set()
            for x in steps:
                x = x if isinstance(x, dict) else {}
                a = x.get("args") if isinstance(x.get("args"), dict) else {}
                key = str(a.get("key") or x.get("action") or "")
                if x.get("ok"):
                    ok_n += 1
                    if x.get("executed"):
                        ex_n += 1
                        applied[key] = a.get("value")
                        for s in _scope_of_key(key):
                            scopes.add(s)
                    elif x.get("queued"):
                        q_n += 1
                else:
                    bad.append("%s:%s" % (key, x.get("error") or "failed"))
            eff["applied"] = applied
            eff["scopes"] = sorted(scopes) if scopes else ["ui"]
            if ok_n == len(steps) and ex_n == len(steps):
                eff["level"] = "executed"
                eff["confirmed"] = True
                eff["immediate"] = True
                eff["truth"] = "%s 已生效：%s" % (tool, "、".join("%s=%s" % (k, v) for k, v in applied.items()))
            elif ok_n > 0 and ex_n > 0:
                eff["level"] = "executed"
                eff["confirmed"] = False
                eff["immediate"] = True
                eff["truth"] = "%s 部分生效（已确认 %d/%d 项：%s；其余入队未确认或失败）" % (
                    tool, ex_n, len(steps), "、".join("%s=%s" % (k, v) for k, v in applied.items()))
            elif ok_n > 0:
                eff["level"] = "queued"
                eff["truth"] = "%s 已入队 %d 项，但前端尚未回执确认生效（executed=false）" % (tool, ok_n)
            else:
                eff["level"] = "failed"
                eff["truth"] = "%s 未能生效（%s）" % (tool, "；".join(bad[:3]) or res.get("error") or "failed")
            if bad and ok_n > 0:
                eff["truth"] += "；失败项：%s" % "；".join(bad[:3])
            return eff
        eff["applied"] = {sid: val} if (res.get("executed") or res.get("queued")) else {}
        eff["scopes"] = _scope_of_key(sid)
        if res.get("ok") and res.get("executed"):
            eff["level"] = "executed"
            eff["confirmed"] = True
            eff["immediate"] = True
            eff["truth"] = "%s=%s 已生效（前端已执行）" % (sid, val)
        elif res.get("ok") and res.get("queued"):
            eff["level"] = "queued"
            eff["truth"] = "%s=%s 已入队，但前端尚未回执确认生效（executed=false，不可当作已生效）" % (sid, val)
        else:
            eff["level"] = "failed"
            eff["truth"] = "%s 未能生效（%s）" % (sid, res.get("error") or res.get("hint") or "failed")
        return eff
    if tool == "style_set_mood":
        steps = res.get("results") if isinstance(res.get("results"), list) else []
        preset = res.get("preset")
        pid_ = preset.get("id") if isinstance(preset, dict) else str(preset or "")
        applied, ok_n, ex_n, bad, scopes = {}, 0, 0, [], set()
        for x in steps:
            x = x if isinstance(x, dict) else {}
            a = x.get("args") if isinstance(x.get("args"), dict) else {}
            key = "%s%s" % (x.get("action") or "", (":" + str(a.get("key") or a.get("name") or a.get("preset") or a.get("layout") or "")) if a else "")
            if x.get("ok"):
                ok_n += 1
                if x.get("executed"):
                    ex_n += 1
                    applied[key] = a.get("value", a.get("on", a.get("preset", a.get("layout", True))))
                    for s in _scope_of_key(a.get("key") or a.get("name") or a.get("preset") or ""):
                        scopes.add(s)
            else:
                bad.append("%s:%s" % (key, x.get("error") or "failed"))
        eff["applied"] = applied
        eff["scopes"] = sorted(scopes) if scopes else ["ui"]
        if res.get("dry_run"):
            eff["level"] = "read"
            eff["truth"] = "预设「%s」仅预览（apply=false），未改动任何设置" % pid_
            return eff
        if steps and ok_n == len(steps) and ex_n == len(steps):
            eff["level"] = "executed"
            eff["confirmed"] = True
            eff["immediate"] = True
            eff["truth"] = "预设「%s」%d 项已生效" % (pid_, ex_n)
        elif ok_n > 0 and ex_n > 0:
            eff["level"] = "executed"
            eff["confirmed"] = False
            eff["immediate"] = True
            eff["truth"] = "预设「%s」部分生效（已确认 %d/%d 项，其余入队未确认或失败）" % (pid_, ex_n, len(steps))
        elif ok_n > 0:
            eff["level"] = "queued"
            eff["truth"] = "预设「%s」%d 项已入队，但前端尚未回执确认生效（executed=false）" % (pid_, ok_n)
        else:
            eff["level"] = "failed"
            eff["truth"] = "预设「%s」入队失败（%s）" % (pid_, "；".join(bad[:2]) or res.get("error") or "failed")
        return eff
    if tool == "play_control":
        act = str(res.get("action") or args.get("action") or "")
        rlt = res.get("result") if isinstance(res.get("result"), dict) else {}
        eff["scopes"] = ["playback"]
        if res.get("executed") and res.get("ok"):
            if rlt.get("noop"):
                eff["level"] = "noop"
                eff["truth"] = "play_control{%s} 无实际变化（本来就在该状态；没有切歌/换歌单）" % act
            else:
                eff["level"] = "executed"
                eff["confirmed"] = True
                eff["immediate"] = True
                eff["applied"] = {"play_control": act}
                eff["truth"] = "播放控制 %s 已执行" % act
        elif res.get("queued"):
            eff["level"] = "queued"
            eff["truth"] = "播放控制 %s 已入队，前端尚未回执确认" % act
        else:
            eff["level"] = "failed"
            eff["truth"] = "播放控制 %s 未生效（%s）" % (act, res.get("error") or "failed")
        return eff
    if tool == "search_and_play":
        rlt = res.get("result") if isinstance(res.get("result"), dict) else {}
        eff["scopes"] = ["playback", "playlist"]
        if res.get("executed") and res.get("ok") and rlt.get("playing") is not False:
            eff["level"] = "executed"
            eff["confirmed"] = True
            eff["immediate"] = True
            eff["applied"] = {"key": rlt.get("key"), "title": rlt.get("title")}
            eff["truth"] = "已切歌并播放：%s" % (rlt.get("title") or rlt.get("key") or "")
        elif res.get("queued"):
            eff["level"] = "queued"
            eff["truth"] = "search_and_play 已入队，前端尚未回执确认"
        else:
            eff["level"] = "failed"
            eff["truth"] = "search_and_play 未生效（%s）" % (res.get("error") or "failed")
        return eff
    if tool in ("regenerate_lyric", "reformat_lyric"):
        eff["level"] = "dispatched"
        eff["scopes"] = ["ui", "lyric"]
        eff["truth"] = "%s 已派发到前端（由前端点击既有控件执行，未回执确认）" % tool
        return eff
    if tool == "proofread_lyric":
        eff["level"] = "executed" if res.get("ok") else "failed"
        eff["truth"] = "歌词校对已生成建议（仅预览，未写入）" if res.get("ok") else "歌词校对失败（%s）" % (res.get("error") or "failed")
        return eff
    eff["level"] = "executed" if res.get("ok") else "failed"
    eff["truth"] = "%s %s" % (tool, "已执行" if res.get("ok") else "未生效")
    return eff


_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_RE_COUNT_CLAIM = re.compile(
    r"(?:共|总共|一共|为你|给你|给您|帮你|挑了|挑出|挑选了?|精选|选出|筛选出|找到|命中|生成|准备了?|整理|列了|列出|以下|这|给你挑了|共为你|共给你)"
    r"[^0-9０-９零一二两三四五六七八九十百]{0,8}([0-9０-９]+|[零一二两三四五六七八九十百]{1,4})\s*首(?!歌单)")
_RE_COUNT_CLAIM2 = re.compile(r"(?<!第)(?<!第 )([0-9０-９]+)\s*首歌")


def _cn_to_int(s):
    s = str(s or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s in _CN_DIGITS:
        return _CN_DIGITS[s]
    total, cur = 0, 0
    for ch in s:
        if ch in _CN_DIGITS:
            cur = _CN_DIGITS[ch]
        elif ch == "十":
            total += (cur or 1) * 10
            cur = 0
        elif ch == "百":
            total += (cur or 1) * 100
            cur = 0
        else:
            return None
    return total + cur


def _claimed_counts(reply):
    """提取回复里声称的“N 首”数量（数字 + 常见中文数字；排除“第 N 首”）。解析不出返回 []。"""
    s = str(reply or "")
    out = []
    for m in _RE_COUNT_CLAIM.finditer(s):
        raw = m.group(1).translate(_FULLWIDTH_DIGITS)
        v = _cn_to_int(raw)
        if v is not None and 0 < v <= 500:
            out.append(v)
    for m in _RE_COUNT_CLAIM2.finditer(s):
        try:
            v = int(m.group(1).translate(_FULLWIDTH_DIGITS))
        except Exception:
            continue
        if 0 < v <= 500:
            out.append(v)
    return sorted(set(out))


def _claim_text(reply):
    """只保留“陈述句”部分用于完成声明检测：以问号收尾 / 含疑问词的小句不算声明。"""
    out = []
    for part in re.split(r"[。；;！!？?\n]+", str(reply or "")):
        seg = part.strip()
        if not seg:
            continue
        if _RE_Q_MARK.search(seg) or re.search(r"(?:吗|呢|是否|要不要|需要我|要我帮|是否要|需不需要)$", seg):
            continue
        if re.search(r"(?:要不要|是否需要|需要我|要我帮你|需要帮你|是否要|想不想)", seg):
            continue
        # 反问/澄清句（请问…哪一首/怎么/如何…）不是完成声明
        if re.search(r"(?:请问|哪一|哪个|哪些|哪首|哪类|哪里|怎么|如何|是什么|什么意思)", seg):
            continue
        out.append(seg)
    return "。".join(out)


def _guard_reply(reply, effects, message="", allow_control=None):
    """W54：回复真实性守门（确定性后处理）。返回 (new_reply, info)。
    info = {rewritten, appended, claims, issues, truths}；降级细节见文件顶部注释。"""
    reply = str(reply or "")
    effects = [e for e in (effects or []) if isinstance(e, dict)]
    try:
        _t0 = [e.get("truth") for e in effects if e.get("truth")]
    except Exception:
        _t0 = []
    info = {"rewritten": False, "appended": False, "claims": [], "issues": [], "truths": _t0}

    def _brief(lines, n=96):
        s = "；".join([str(x) for x in (lines or []) if x])
        return (s[:n] + "…") if len(s) > n else s

    try:
        action_effs = [e for e in effects if e.get("level") != "read" and e.get("tool") != "create_mood_playlist"]
        mood_effs = [e for e in effects if e.get("tool") == "create_mood_playlist"]
        mood_applied = [e for e in mood_effs if e.get("level") in ("executed", "queued", "failed")]
        action_effs = action_effs + mood_applied
        confirmed = [e for e in action_effs if e.get("confirmed") and e.get("level") in ("executed", "saved")]
        instant = [e for e in confirmed if e.get("immediate")]
        unconfirmed = [e for e in action_effs if e.get("level") in ("queued", "dispatched")]
        dispatched = [e for e in action_effs if e.get("level") == "dispatched"]
        bad = [e for e in action_effs if e.get("level") in ("failed", "not_executed")]
        noop = [e for e in action_effs if e.get("level") == "noop"]
        read_generated = any(e.get("level") == "read" for e in mood_effs)
        ct = _claim_text(reply)
        claims = []
        if _RE_CLAIM_DONE.search(ct) or _RE_CLAIM_FUTURE_EFFECT.search(ct):
            claims.append("done")
        if _RE_CLAIM_PROMISE.search(ct) and not action_effs and not read_generated:
            claims.append("promise")
        if _RE_CLAIM_PROMISE.search(ct) and read_generated:
            claims.append("promise_read")
        if _RE_CLAIM_MV.search(ct):
            claims.append("mv")
        if _RE_CLAIM_OPACITY.search(ct):
            claims.append("opacity")
        if _RE_CLAIM_PLAYLIST.search(ct):
            claims.append("playlist")
        if _RE_CLAIM_FULLSCREEN.search(ct):
            claims.append("fullscreen")
        if _RE_CLAIM_PLAYBACK.search(ct):
            claims.append("playback")
        claims = sorted(set(claims))
        info["claims"] = claims
        scopes = set()
        for e in instant:
            for s in (e.get("scopes") or []):
                scopes.add(s)
        truth_lines = [e.get("truth") for e in action_effs if e.get("truth")]
        count_truths = [e.get("truth") for e in (mood_effs + [x for x in effects if x.get("tool") == "search_songs"]) if e.get("truth")]
        # R1：主题覆盖
        for c in ("mv", "opacity", "playlist", "fullscreen", "playback"):
            if c in claims and c not in scopes:
                src = _brief(truth_lines) or "本次没有执行任何动作"
                info["issues"].append("回复声称「%s」，但本次没有对应的已确认改动（%s）" % (_CLAIM_TOPIC_NAMES.get(c, c), src))
        if "done" in claims and not confirmed and not read_generated and not dispatched:
            # 注：frontend 派发类（regenerate_lyric/reformat_lyric）属于「已派发未回执」，不按虚假成功改写，只在末尾追加真实说明（见下）
            src = _brief(truth_lines) or "本次没有执行任何动作（actions 为空）"
            info["issues"].append("回复声称已完成，但没有任何已确认执行成功的动作（%s）" % src)
        if "promise" in claims:
            info["issues"].append("回复说正在处理/请稍等，但本次没有派发任何动作（actions 为空），界面不会变化；请不要只回承诺，应直接调用工具")
        if "promise_read" in claims:
            info["issues"].append("回复只说正在生成/请稍等，没有给出真实结果（%s），请直接播报歌单名称、数量与去向" % (_brief(truth_lines) or "只读生成已完成"))
        # R5：数量口径
        claim_nums = _claimed_counts(ct)
        for e in effects:
            if e.get("tool") not in ("create_mood_playlist", "search_songs"):
                continue
            real = e.get("count")
            if real is None:
                continue
            for n in claim_nums:
                if n == real:
                    continue   # 回复里的数量与真实命中一致 → 不报问题
                info["issues"].append("回复说 %d 首，实际%s %s 首（%s）" % (
                    n, "严格命中" if e.get("tool") == "create_mood_playlist" else "命中", real, e.get("truth") or ""))
            break
        # 去重保持顺序
        seen = set()
        issues = []
        for x in info["issues"]:
            if x not in seen:
                seen.add(x)
                issues.append(x)
        info["issues"] = issues
        # ---- 组装 ----
        if issues:
            if truth_lines:
                head = "【实际结果·系统核对】" + "；".join(truth_lines[:6]) + "。"
            elif count_truths:
                head = "【实际结果·系统核对】" + "；".join(count_truths[:3]) + "。"
            else:
                head = "【实际结果·系统核对】本次没有执行任何动作，界面上不会有变化。"
            # 原因先过 _censor 截断，固定尾注（不属实/以本核对为准）始终保留在末尾，不被截掉
            why = "（原因：%s；原回复中的完成说法不属实，请以本核对为准）" % _brief(issues[:3], 280)
            info["rewritten"] = True
            return (_censor(head, 420) + _censor(why, 460) + "\n" + reply), info
        if action_effs and (bad or unconfirmed or noop or any(not e.get("confirmed") for e in confirmed)):
            notes = [e.get("truth") for e in action_effs if e.get("truth") and not (e.get("confirmed") and e.get("immediate"))]
            if notes:
                info["appended"] = True
                return (reply + "\n【系统核对】" + _censor("；".join(notes[:6]), 280)), info
        return reply, info
    except Exception as exc:
        # 降级：解析/组装失败绝不改原意，也绝不把未确认当成功 —— 只保守追加提示
        try:
            info["issues"].append("guard_error:%s" % type(exc).__name__)
            return (reply + "\n（系统核对：本次动作的真实执行结果未能自动校验，请以界面实际变化为准）"), info
        except Exception:
            return reply, info


def _guard_public(info):
    """给接口/审计用的守门摘要（不含长文本，便于落盘）。"""
    info = info if isinstance(info, dict) else {}
    return {"rewritten": bool(info.get("rewritten")), "appended": bool(info.get("appended")),
            "claims": list(info.get("claims") or []), "issues": [_censor(x, 160) for x in (info.get("issues") or [])][:6]}


def _effects_public(effects):
    out = []
    for e in effects or []:
        if not isinstance(e, dict):
            continue
        out.append({"tool": e.get("tool"), "level": e.get("level"), "confirmed": bool(e.get("confirmed")),
                    "immediate": bool(e.get("immediate")), "applied": e.get("applied") or {},
                    "count": e.get("count"), "truth": e.get("truth") or ""})
    return out


# ---------------------------------------------------------------- W56：多层 Skill 嵌套路由（L0 元路由卡 → L1 场景 Skill → L2 子场景 Skill）
# 契约：work/w56_contract/CONTRACT.md。S1 只声明需求（task + need_json/need_vision/tags），经
# skill_router.invoke_task 交给 W56-A 能力路由/统一网关（注入 adapter 或模块自动发现）；
# 本模块不直连模型、不按尺寸/档位硬绑 provider、不自建 fallback。
# 开关：BM_W56_SKILLS=0(默认，完全走原平铺流程)/1|on(全开)/按场景(lyric,ui.mv,playlist.mood_bili)。
# 回退：flag 关 / adapter 不可用 / L0 路由失败 / 路由场景未启用 → 返回 None 回退原平铺流程。
# 宿主硬闸门（工具/参数白名单、allow_control、_guard_reply）全部保留，并追加场景闸门 denied_scene_scope。
def _skills_tool_in_scope(name, scene_scope):
    if scene_scope is None:
        return True
    try:
        if _skills is not None and hasattr(_skills, "tool_allowed"):
            return bool(_skills.tool_allowed(name, scene_scope))
    except Exception:
        pass
    return name in set(scene_scope or ())


def _skill_chat_mode(pid, st):
    """BM_W56_SKILLS 开启（全开或按场景）+ skills 目录可用 → 'nested'；默认 0/off → ''（平铺旧流程）。不看模型尺寸/provider。"""
    if _skills is None:
        return ""
    try:
        if not _skills.skills_enabled():
            return ""
        if not (_skills.load_skills() or {}).get("ok"):
            return ""
        return "nested"
    except Exception:
        return ""


def _skill_public_info():
    if _skills is None:
        return {"available": False, "reason": "skill_router_unavailable"}
    try:
        return _skills.public_info("assistant", tool_names=list(TOOL_MAP.keys()))
    except Exception as exc:
        return {"available": False, "reason": "skill_router_error:%s" % type(exc).__name__}


def _skill_sum_usage(u1, u2):
    a = u1 if isinstance(u1, dict) else {}
    b = u2 if isinstance(u2, dict) else {}
    pt = int(a.get("prompt_tokens") or 0) + int(b.get("prompt_tokens") or 0)
    ct = int(a.get("completion_tokens") or 0) + int(b.get("completion_tokens") or 0)
    return {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct}


def _skill_invoke_task(task, messages, scene=None, sub_scene=None, max_tokens=512, temperature=0.2, timeout=None):
    """声明 task 需求 → W56-A 能力路由/统一网关（adapter）；不直连模型、不选 provider、不 fallback。"""
    if _skills is None:
        return {"ok": False, "error": "skill_router_unavailable", "task": task}
    try:
        return _skills.invoke_task(task, messages, scene=scene, sub_scene=sub_scene, platform="assistant",
                                   max_tokens=max_tokens, temperature=temperature, timeout=timeout)
    except Exception as exc:
        return {"ok": False, "error": "skill_invoke_error:%s" % type(exc).__name__, "task": task}


def _skill_route_step(pid, message, ctx, allow_control):
    """第一步：规则预判（零 token）+ 能力路由执行 L0 路由 task（默认 console_route）→ 输出 {scene, sub_scene?, confidence, need_tools}。"""
    sk = _skills
    rule = sk.rule_route(message, ctx)
    llm = _skill_invoke_task(sk.route_task(), sk.router_messages(message, ctx, allow_control=allow_control, platform="assistant"),
                             max_tokens=96, temperature=0.0)
    parsed = None
    if llm.get("ok"):
        parsed = sk.normalize_route(_extract_json(llm.get("content")))
    route = sk.merge_route(parsed, rule, message=message)
    return route, (llm.get("usage") or {}), float(llm.get("elapsed_sec") or 0.0), bool(llm.get("ok")), llm


def _chat_nested(pid, st, sid, message, ctx, allow_control, mode="nested"):
    """多层 Skill 嵌套对话：L0 路由（task=console_route）→ 加载 L1/L2 Skill + 场景工具子集 → 执行（场景闸门）→ 回复守门。
    adapter 不可用 / 路由失败 / 场景未启用 / 路由异常 → 返回 None，由 _handle_chat 回退平铺旧流程（不中断服务）。"""
    sk = _skills
    t0 = time.time()
    try:
        route, r_usage, r_elapsed, r_ok, r_llm = _skill_route_step(pid, message, ctx, allow_control)
    except Exception:
        return None
    if not r_ok:
        return None
    try:
        if not sk.skills_enabled(route.get("scene"), route.get("sub_scene")):
            return None   # 按场景开启：本轮场景未启用 → 平铺旧流程
    except Exception:
        return None
    plan = sk.build_plan(route.get("scene"), route.get("sub_scene"), "assistant",
                         message=message, allow_control=allow_control, ctx=ctx, tool_map=TOOL_MAP,
                         need_tools=route.get("need_tools"))
    allowed = list(plan.get("allowed_tools") or [])
    exec_scene, exec_sub = plan.get("scene"), plan.get("sub_scene")
    exec_task = plan.get("router_task") or sk.task_for(exec_scene, exec_sub)
    messages = [
        {"role": "system", "content": plan.get("system_prompt") or _SYSTEM_PROMPT},
        {"role": "user", "content": _user_prompt(message, ctx, allow_control)},
    ]
    t1 = time.time()
    llm = _skill_invoke_task(exec_task, messages, scene=exec_scene, sub_scene=exec_sub,
                             max_tokens=(384 if st.get("kind") == "local" else 512), temperature=0.2)
    llm_elapsed = round(time.time() - t1, 2)
    skill_pub = sk.public_route(route, plan)
    skill_pub["route_tokens"] = {"prompt": int((r_usage or {}).get("prompt_tokens") or 0),
                                 "completion": int((r_usage or {}).get("completion_tokens") or 0)}
    skill_pub["steps"] = 2
    skill_pub["mode"] = mode
    skill_pub["route_task"] = r_llm.get("task") or sk.route_task()
    skill_pub["exec_task"] = exec_task
    skill_pub["router_provider"] = llm.get("provider_id")
    skill_pub["router_tier"] = llm.get("tier")
    if not llm.get("ok"):
        if str(llm.get("error") or "").startswith("router_adapter_unavailable"):
            return None   # adapter 不可用 → 回退平铺（不自己直连、不自己选模型）
        rec = _audit_append({"kind": "chat", "session_id": sid, "provider": pid, "allow_control": allow_control,
                             "message_preview": _censor(message, 60), "message_len": len(message),
                             "outcome": "llm_failed", "error": str(llm.get("error"))[:160],
                             "mode": "nested", "skill": skill_pub, "actions": []})
        return {"ok": False, "error": "llm_call_failed", "detail": llm.get("error"), "provider": pid,
                "provider_label": st.get("label") or pid, "reply": "大模型调用失败：%s" % llm.get("error"),
                "actions": [], "elapsed_sec": round(time.time() - t0, 2), "audit_id": rec["audit_id"],
                "mode": "nested", "skill": skill_pub, "route_elapsed_sec": round(r_elapsed, 2),
                "version": VERSION}
    content = str(llm.get("content") or "")
    obj = _extract_json(content)
    parsed = False
    reply = ""
    raw_actions = []
    if isinstance(obj, dict) and ("reply" in obj or "actions" in obj or "tool_calls" in obj):
        parsed = True
        reply = str(obj.get("reply") or "").strip()
        ra = obj.get("actions")
        if not isinstance(ra, list):
            ra = obj.get("tool_calls") if isinstance(obj.get("tool_calls"), list) else []
        raw_actions = ra[:MAX_ACTIONS]
    else:
        reply = _THINK_RE.sub("", content).strip()
    reply = _censor(reply, 1200)

    actions = []
    for a in raw_actions:
        if not isinstance(a, dict):
            continue
        tool_name = a.get("tool") or a.get("name") or a.get("function")
        args = a.get("args")
        if not isinstance(args, dict):
            args = a.get("arguments") if "arguments" in a else a.get("params")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {}
            if not isinstance(args, dict):
                args = {}
        actions.append(_execute_one(tool_name, args, ctx, allow_control, lambda: pid, scene_scope=allowed))

    ui_actions = [a["ui_action"] for a in actions if a.get("ui_action")]
    if not reply:
        if actions:
            reply = "已处理 %d 个动作：%s" % (len(actions), "、".join(str(a.get("tool")) for a in actions))
        else:
            reply = "（模型未返回文字内容）"
    reply_model = reply
    effects = [_effect_of_action(a) for a in actions]
    reply, guard_info = _guard_reply(reply_model, effects, message, allow_control)
    if len(reply) > 1800:
        reply = reply[:1800] + "…"
    guard_pub = _guard_public(guard_info)
    effects_pub = _effects_public(effects)
    usage2 = llm.get("usage") or {}
    usage = _skill_sum_usage(r_usage, usage2)
    elapsed = round(time.time() - t0, 2)
    rec = _audit_append({
        "kind": "chat", "session_id": sid, "provider": pid, "provider_label": st.get("label") or pid,
        "model": llm.get("model"), "router_provider": llm.get("provider_id"), "router_tier": llm.get("tier"),
        "allow_control": allow_control, "mode": "nested", "skill": skill_pub,
        "message_preview": _censor(message, 60), "message_len": len(message),
        "reply_preview": _censor(reply, 80), "parsed": parsed,
        "reply_guard": guard_pub,
        "actions": _actions_audit(actions), "outcome": "ok",
        "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
        "elapsed_sec": elapsed,
    })
    return {
        "ok": True, "parsed": parsed, "reply": reply, "reply_model": reply_model, "reply_guard": guard_pub,
        "action_effects": effects_pub, "actions": actions, "ui_actions": ui_actions,
        "provider": pid, "provider_label": st.get("label") or pid, "model": llm.get("model"),
        "router_provider": llm.get("provider_id"), "router_tier": llm.get("tier"),
        "allow_control": allow_control, "session_id": sid, "usage": usage,
        "llm_elapsed_sec": llm_elapsed, "route_elapsed_sec": round(r_elapsed, 2), "elapsed_sec": elapsed,
        "audit_id": rec["audit_id"],
        "finish_reason": llm.get("finish_reason"), "version": VERSION,
        "mode": "nested", "skill": skill_pub, "steps": 2,
    }


# ---------------------------------------------------------------- POST /api/assistant/chat
def handle_chat(body):
    try:
        return _handle_chat(body)
    except Exception as exc:
        return {"ok": False, "error": "internal_error: %s" % type(exc).__name__,
                "reply": "内部错误，未执行任何操作", "actions": [], "version": VERSION}


def _handle_chat(body):
    if not isinstance(body, dict):
        return {"ok": False, "error": "invalid_body", "reply": "", "actions": []}
    message = body.get("message")
    if not isinstance(message, str) or not message.strip():
        return {"ok": False, "error": "invalid_message", "reply": "请输入内容", "actions": []}
    message = message.strip()
    if len(message) > MAX_MESSAGE_LEN:
        message = message[:MAX_MESSAGE_LEN]
    sid = body.get("session_id")
    sid = sid.strip()[:MAX_SESSION_LEN] if isinstance(sid, str) else ""
    allow_control = body.get("allow_control") is True
    ctx = _clean_context(body.get("context"))
    provider = body.get("provider")
    provider = str(provider).strip() if isinstance(provider, str) else ""
    if provider.lower() in ("auto", "default"):
        provider = ""

    pid, perr, st = _resolve_pid(provider, ensure_local=True)
    if perr:
        rec = _audit_append({"kind": "chat", "session_id": sid, "provider": pid or provider,
                             "allow_control": allow_control, "message_preview": _censor(message, 60),
                             "message_len": len(message), "outcome": "provider_error", "error": perr[:160],
                             "actions": []})
        return {"ok": False, "error": perr.split(":", 1)[0], "detail": perr, "provider": pid or provider,
                "reply": "模型暂不可用：%s" % perr.split(":", 1)[-1].strip(), "actions": [], "audit_id": rec["audit_id"],
                "version": VERSION}

    # W56：多层 Skill 嵌套路由（BM_W56_SKILLS 默认 0=关闭 → 原平铺流程不变）
    _nested_mode = _skill_chat_mode(pid, st)
    if _nested_mode:
        _nested_res = _chat_nested(pid, st, sid, message, ctx, allow_control, _nested_mode)
        if _nested_res is not None:
            return _nested_res
    is_local = (st.get("kind") == "local")
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": _user_prompt(message, ctx, allow_control)},
    ]
    t0 = time.time()
    llm = _call_llm(pid, messages, max_tokens=(384 if is_local else 512), temperature=0.2)
    llm_elapsed = round(time.time() - t0, 2)
    if not llm.get("ok"):
        rec = _audit_append({"kind": "chat", "session_id": sid, "provider": pid, "allow_control": allow_control,
                             "message_preview": _censor(message, 60), "message_len": len(message),
                             "outcome": "llm_failed", "error": str(llm.get("error"))[:160], "actions": []})
        return {"ok": False, "error": "llm_call_failed", "detail": llm.get("error"), "provider": pid,
                "provider_label": st.get("label") or pid, "reply": "大模型调用失败：%s" % llm.get("error"),
                "actions": [], "elapsed_sec": llm_elapsed, "audit_id": rec["audit_id"], "version": VERSION}

    content = str(llm.get("content") or "")
    obj = _extract_json(content)
    parsed = False
    reply = ""
    raw_actions = []
    if isinstance(obj, dict) and ("reply" in obj or "actions" in obj or "tool_calls" in obj):
        parsed = True
        reply = str(obj.get("reply") or "").strip()
        ra = obj.get("actions")
        if not isinstance(ra, list):
            ra = obj.get("tool_calls") if isinstance(obj.get("tool_calls"), list) else []
        raw_actions = ra[:MAX_ACTIONS]
    else:
        reply = _THINK_RE.sub("", content).strip()
    reply = _censor(reply, 1200)

    actions = []
    for a in raw_actions:
        if not isinstance(a, dict):
            continue
        tool_name = a.get("tool") or a.get("name") or a.get("function")
        args = a.get("args")
        if not isinstance(args, dict):
            args = a.get("arguments") if "arguments" in a else a.get("params")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {}
            if not isinstance(args, dict):
                args = {}
        actions.append(_execute_one(tool_name, args, ctx, allow_control, lambda: pid))

    ui_actions = [a["ui_action"] for a in actions if a.get("ui_action")]
    if not reply:
        if actions:
            reply = "已处理 %d 个动作：%s" % (len(actions), "、".join(str(a.get("tool")) for a in actions))
        else:
            reply = "（模型未返回文字内容）"
    # W54：执行后按真实结果核对回复（防虚假成功）——只改/追加不实之处，正常回答原样保留
    reply_model = reply
    effects = [_effect_of_action(a) for a in actions]
    reply, guard_info = _guard_reply(reply_model, effects, message, allow_control)
    if len(reply) > 1800:
        reply = reply[:1800] + "…"   # 保留换行结构（_censor 会把换行压成空格，这里不压）
    guard_pub = _guard_public(guard_info)
    effects_pub = _effects_public(effects)
    usage = llm.get("usage") or {}
    elapsed = round(time.time() - t0, 2)
    rec = _audit_append({
        "kind": "chat", "session_id": sid, "provider": pid, "provider_label": st.get("label") or pid,
        "model": llm.get("model"), "allow_control": allow_control,
        "message_preview": _censor(message, 60), "message_len": len(message),
        "reply_preview": _censor(reply, 80), "parsed": parsed,
        "reply_guard": guard_pub,
        "actions": _actions_audit(actions), "outcome": "ok",
        "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
        "elapsed_sec": elapsed,
    })
    return {
        "ok": True, "parsed": parsed, "reply": reply, "reply_model": reply_model, "reply_guard": guard_pub,
        "action_effects": effects_pub, "actions": actions, "ui_actions": ui_actions,
        "provider": pid, "provider_label": st.get("label") or pid, "model": llm.get("model"),
        "allow_control": allow_control, "session_id": sid, "usage": usage,
        "llm_elapsed_sec": llm_elapsed, "elapsed_sec": elapsed, "audit_id": rec["audit_id"],
        "finish_reason": llm.get("finish_reason"), "version": VERSION,
    }


# ---------------------------------------------------------------- POST /api/assistant/action
def handle_action(body):
    try:
        return _handle_action(body)
    except Exception as exc:
        return {"ok": False, "error": "internal_error: %s" % type(exc).__name__, "actions": [], "version": VERSION}


def _handle_action(body):
    if not isinstance(body, dict):
        return {"ok": False, "error": "invalid_body", "actions": []}
    tool_name = body.get("tool")
    args = body.get("args") if isinstance(body.get("args"), dict) else {}
    sid = body.get("session_id")
    sid = sid.strip()[:MAX_SESSION_LEN] if isinstance(sid, str) else ""
    allow_control = body.get("allow_control") is True
    ctx = _clean_context(body.get("context"))
    if body.get("report_only") is True:
        # 前端执行完 ui_action 后的回报（仅审计，不再执行）
        ui_res = body.get("ui_result") if isinstance(body.get("ui_result"), dict) else {}
        ok_flag = ui_res.get("ok") is True
        rec = _audit_append({
            "kind": "ui_report", "session_id": sid, "tool": str(tool_name)[:40],
            "args_keys": sorted([str(k) for k in args.keys()]) if isinstance(args, dict) else [],
            "allow_control": allow_control, "outcome": ("ui_executed" if ok_flag else "ui_failed"),
            "detail": _censor(ui_res.get("detail") or "", 200),
        })
        return {"ok": True, "reported": True, "audit_id": rec["audit_id"], "version": VERSION}
    pid = ""
    if tool_name == "proofread_lyric" and allow_control:
        pid, perr, _st = _resolve_pid(body.get("provider"), ensure_local=True)
        if perr:
            rec = _audit_append({"kind": "action", "session_id": sid, "provider": pid or "", "tool": "proofread_lyric",
                                 "allow_control": allow_control, "outcome": "provider_error", "error": perr[:160]})
            return {"ok": False, "error": perr.split(":", 1)[0], "detail": perr,
                    "reply": "模型暂不可用：%s" % perr.split(":", 1)[-1].strip(), "actions": [],
                    "audit_id": rec["audit_id"], "version": VERSION}
    one = _execute_one(tool_name, args, ctx, allow_control, lambda: pid)
    actions = [one]
    if one["status"] == "ok":
        reply = "已执行 %s" % one["tool"]
    elif one["status"] == "dispatched":
        reply = "已派发 %s 到前端执行" % one["tool"]
    elif one["status"] == "denied_need_allow_control":
        reply = "未执行：需要先开启「允许 AI 接管操作」"
    else:
        reply = "未执行成功：%s" % (one.get("error") or one["status"])
    rec = _audit_append({
        "kind": "action", "session_id": sid, "tool": one["tool"], "args_keys": one["args_keys"],
        "level": one["level"], "allow_control": allow_control, "outcome": one["status"],
        "error": one.get("error"), "detail": _censor(reply, 100),
    })
    return {"ok": one["status"] in ("ok", "dispatched"), "reply": reply, "actions": actions,
            "ui_actions": [one["ui_action"]] if one.get("ui_action") else [],
            "allow_control": allow_control, "audit_id": rec["audit_id"], "version": VERSION}


# ---------------------------------------------------------------- 审计读取（给 app.py 可选挂载）
def audit_payload(limit=50):
    return {"ok": True, "audit": get_audit(limit), "version": VERSION}


# ---------------------------------------------------------------- 行为事件（W50 监控台全量记录：USER / AI / TOOL / SYS / FX）
UI_EVENT_PATH = os.environ.get("BM_ASSISTANT_UI_EVENTS_PATH") or os.path.join(_MOD_DIR, "ui_events.jsonl")
MAX_UI_EVENTS = 400
MAX_UI_EVENT_TEXT = 4000
UI_EVENT_KINDS = ("user", "llm", "tool", "sys", "fx")
_UI_EVENTS = []
_UI_EVENTS_LOCK = threading.RLock()


def _ui_event_censor(text, maxlen=MAX_UI_EVENT_TEXT):
    """与 _censor 同一组脱敏规则，但保留换行（AI 回复/用户多行输入可读）。"""
    s = text if isinstance(text, str) else ("" if text is None else str(text))
    for pat, rep in _SENS_PATTERNS:
        s = pat.sub(rep, s)
    s = s.replace("\r", "").strip()
    if maxlen and len(s) > maxlen:
        s = s[:maxlen] + "…"
    return s


def _ui_event_clean_meta(meta):
    if meta is None:
        return None
    if isinstance(meta, str):
        return _ui_event_censor(meta, 300)
    if not isinstance(meta, dict):
        return None
    out = {}
    for k, v in list(meta.items())[:16]:
        kk = re.sub(r"[^a-zA-Z0-9_\-\.]", "", str(k))[:32]
        if not kk:
            continue
        if v is None or isinstance(v, bool):
            out[kk] = v
        elif isinstance(v, (int, float)):
            out[kk] = v
        else:
            out[kk] = _ui_event_censor(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str), 200)
    return out


def _ui_event_append(rec):
    with _UI_EVENTS_LOCK:
        _UI_EVENTS.append(rec)
        overflow = len(_UI_EVENTS) - MAX_UI_EVENTS
        if overflow > 0:
            del _UI_EVENTS[:overflow]
    try:
        path = UI_EVENT_PATH
        d = os.path.dirname(path)
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:
        pass
    return rec


def handle_ui_event(body):
    """POST /api/assistant/ui_event：记录一条前端行为事件并落盘 ui_events.jsonl。

    body: {kind, text, meta?, ts?}；kind ∈ user/llm/tool/sys/fx；text 脱敏 + 截断 4000 字；不写任何用户数据。
    返回: {ok, stored, event?, error?, version}
    """
    try:
        if not isinstance(body, dict):
            return {"ok": False, "stored": False, "error": "bad_body", "version": VERSION}
        kind = str(body.get("kind") or "").strip().lower()[:12]
        if kind not in UI_EVENT_KINDS:
            return {"ok": False, "stored": False, "error": "unknown_kind", "version": VERSION}
        text = body.get("text")
        text = "" if text is None else str(text)
        text = _ui_event_censor(text, MAX_UI_EVENT_TEXT)
        if not text.strip():
            return {"ok": False, "stored": False, "error": "empty_text", "version": VERSION}
        try:
            ts = float(body.get("ts"))
            if not (0 < ts < time.time() + 86400 * 2):
                ts = time.time()
        except Exception:
            ts = time.time()
        rec = {
            "id": "ue_" + secrets.token_hex(6),
            "ts": round(ts, 3),
            "ts_iso": _now_iso(ts),
            "kind": kind,
            "text": text,
            "meta": _ui_event_clean_meta(body.get("meta")),
        }
        _ui_event_append(rec)
        return {"ok": True, "stored": True, "event": copy.deepcopy(rec), "version": VERSION}
    except Exception as e:
        return {"ok": False, "stored": False, "error": str(e)[:100], "version": VERSION}


def get_ui_events(limit=100):
    """最近 N 条行为事件：内存环形优先；内存为空时从 ui_events.jsonl 末尾补读（按行解析，坏行跳过）。"""
    try:
        if isinstance(limit, bool) or not isinstance(limit, int):
            limit = 100
        if limit <= 0:
            return []
        limit = min(limit, 500)
        with _UI_EVENTS_LOCK:
            if _UI_EVENTS:
                return copy.deepcopy(list(_UI_EVENTS[-limit:]))
        path = UI_EVENT_PATH
        if not os.path.isfile(path):
            return []
        rows = []
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if isinstance(obj, dict) and obj.get("kind") in UI_EVENT_KINDS:
                    rows.append(obj)
        return copy.deepcopy(rows[-limit:])
    except Exception:
        return []


def ui_events_payload(limit=100):
    return {"ok": True, "events": get_ui_events(limit), "version": VERSION}
