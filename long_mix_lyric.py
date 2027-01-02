# -*- coding: utf-8 -*-
"""长混剪 / 多专辑 / 多首歌拼接视频 —— 动态拼接歌词模块（W9-E）。

设计目标（对应用户需求）：
1. 开启字幕自动生成后，长视频按播放进度「无感逐步拼接」歌词：
   先识别第一首并截出/对齐时间轴 → 立即显示第一首歌词 → 后台继续识别后续各首并不断追加/更新到现有歌词后面；
   已显示的行永不修改（append-only），前端只做增量追加/尾部替换，不整段闪跳。
2. 拼接速度必须快于播放速度：后台按「领先播放的提前量」优先处理首曲与在播区间，串行/分块推进；
   调度器持续估算剩余工作量，若预测播完前无法完成则自动逐级降级（full → fast → survival → emergency），
   保证播完时整视频歌词已覆盖（允许低置信度/比例定位并明确标记 degraded）。
3. 支持静音/间隔（ASR 句间长静音切歌）、串烧标题（标题/简介/评论解析歌单与时间戳）、
   连唱（无静音间隔时靠「前缀识别 + 尾部文本不匹配 + 再次识别」拆分）。
4. 复用现有缓存/档案（同视频已算过不重复）：优先读取 `lyric_archive` / 现有完整歌词缓存；
   已有 ASR 缓存直接复用；阶段检查点可断点续跑。
5. CPU / 核显降级逐步完成：无 CUDA / 慢速时自动进入 survival 轻量模式：
   有歌单/时间戳时直接按元数据边界做原词比例/锚点定位（仅短探测或零 ASR），无歌单时用短探测 + 能量边界/等分窗口，
   单线程逐步完成并标记 timeline_suspect。
6. 本模块**纯逻辑 + 可注入依赖**，只依赖标准库，不在导入期加载 app/lyrics/smart_lyric/网络/GPU；
   真实后端依赖全部在 `build_prod_deps()` 中懒加载包装，离线测试通过 mock deps 注入。

对接说明（详细见 long_mix_design.md）：
- 调度器：`LongMixScheduler(item, deps=..., config=...)`，主循环反复调用 `tick()`；`seek(playhead)` 跳转；
  `snapshot()/get_result()/export_state()/import_state()` 供接口与断点续跑。
- 线程 runner：`start_long_mix(item, deps=..., background=True)` / `get_long_mix_status(key)` / `stop_long_mix(key)`。
- 纯函数：`is_long_mix_candidate` / `parse_title_tracklist` / `cluster_asr_lines` / `fit_lrc_to_asr` /
  `align_sung_excerpt` / `clean_asr_lines` / `compute_delta` / `merge_append_only`。
- 与现有后端接入点（不改动这些文件，只在此声明契约）：
  * smart_lyric：`classify_video`（montage_gmv_cover / multi_song）判定入口；`read_cached_asr` 复用 ASR 缓存；
    `_segment_asr_once` / `run_asr_full` 做分段串行 ASR（经 moni_log.gpu_slot 唯一槽位）；
    `_search_lrc_by_title` / `_search_lrc_by_snippets` / `_best_lyric_for_song` 做识曲与原词匹配；
    `start_background` 的 bg_subtitle_auto_enabled / bg_auto_gate / manual priority 闸门可直接复用。
  * lyrics：`_read_cache / _write_cache / _finalize_and_cache / _attach_phonetics / LYRIC_CACHE_VER` 读写完成结果；
    **部分结果不要写入 lyrics/<key>.json**（避免被单曲缓存体检误判），完成后再固化。
  * lrc_retime：`reconcile_aligned_lines(clean, aligned, dur)` 是纯函数，可在每段对齐后做顺序无关回填/安全降级；
    `retime_lines(item, lines)` 会以整视频 item 视角重打轴并覆盖整视频缓存，**不要按单个片段直接调用**。
  * lyric_archive：由 W9-D 提供；本模块通过 `deps['archive_get'] / deps['archive_put']` 接入，
    期望契约：按视频 key/音频指纹读取已固化歌词 dict（含 lines/long_mix_done/source 等），完成时写回。
    若其函数名不同，只需改 `build_prod_deps()` 内的适配，不动调度逻辑。
"""
from __future__ import annotations

import bisect
import difflib
import html
import json
import math
import os
import re
import threading
import time

__all__ = [
    'MODULE_VERSION', 'DEFAULT_CONFIG', 'TIERS', 'TIER_ORDER',
    'LongMixScheduler', 'LongMixRunner', 'start_long_mix', 'get_long_mix_status',
    'stop_long_mix', 'run_sync', 'drive', 'is_long_mix_candidate', 'parse_title_tracklist',
    'cluster_asr_lines', 'detect_silence_gaps', 'fit_lrc_to_asr', 'align_sung_excerpt',
    'clean_asr_lines', 'compute_delta', 'merge_append_only', 'norm_text', 'build_prod_deps',
]

MODULE_VERSION = 'longmix-1.5-p1quality2'
TIERS = ('full', 'fast', 'survival')
TIER_ORDER = ('survival', 'fast', 'full')  # 索引越小越轻量
TIER_LABELS = {
    'full': '完整模式（连续分段 ASR + 识曲锚点对齐）',
    'fast': '快速模式（缩短分块 + 轻量对齐）',
    'survival': '降级模式（歌单元数据/短探测 + 比例定位，逐步完成）',
}

DEFAULT_CONFIG = {
    # 触发与边界
    'min_duration': 900.0,          # 兜底：>= 该时长视作长视频候选（360~900s 普通单曲/长 Live 不误入长混剪，标题/歌单特征仍可触发）
    'silence_min_gap': 6.0,         # 判定换歌的最小声学静音（ASR 行尾到下一句开头）
    'min_song_sec': 25.0,           # 最小时长片段（更短的簇并入邻段）
    'max_song_sec': 480.0,          # 片段合并上限（避免把两首短歌硬并成一首）
    'boundary_lead': 0.8,           # 片段起点相对首句人声的提前量
    'boundary_trail': 0.5,          # 静音切点相对下一首首句人声的提前量
    'leading_gap_allow': 60.0,      # 片头纯器乐/前奏静音允许跨度（影响 stable_until）
    # ASR 分块 / 提前量
    'first_chunk_sec': 55.0,        # 首次 ASR 小块（低延迟出第一首）
    'asr_chunk_sec': 150.0,         # full 模式后续分块
    'fast_chunk_sec': 90.0,         # fast 模式分块
    'lead_target_sec': 90.0,        # 目标领先播放量（信息/统计用）
    'max_attempts': 2,              # 识别重试上限
    'identify_max_lines': 10,       # 识曲/锚点只取片段前缀若干行（避免连唱时被后一首带偏）
    'identify_max_span': 70.0,
    'switch_min_span': 20.0,        # 连唱拆分：尾部不匹配人声最小跨度
    'switch_min_score': 0.45,       # 连唱拆分：新歌识别置信度下限
    'partial_fallback_sec': 45.0,   # 开放片段等待识曲失败多久后回退为 ASR 原句
    # 对齐 / 合并
    'min_line_gap': 0.18,           # 全局歌词行最小间隔
    'allow_scale': True,            # 允许线性变速拟合
    'align_scale_range': (0.80, 1.25),
    'align_match_sim': 0.62,
    'align_min_matched': 2,
    'align_min_ratio': 0.30,
    'align_fill_interior_asr': True,
    # 复用 / 检查点
    'reuse_min_ratio': 0.70,        # 旧完整缓存可复用所需末行覆盖比例
    'checkpoint_every_sec': 10.0,
    # 降级模式
    'survival_probe_sec': 240.0,    # W79-Iter3：survival 每段探测扩到整段（240s 网格），确保有足够 ASR 锚点与原词对齐
    'survival_asr_budget_sec': 900.0,  # 单曲累计 ASR 墙钟预算，超出后回退短探测 18s 保证不拖垮播放
    'survival_guess_sec': 180.0,    # survival 无歌单/无能量边界时的猜测窗口
    'max_lag_sec': 25.0,            # 播放头领先已就绪歌词的最大容忍滞后
    'first_grace_sec': 30.0,        # 首次出词前的宽限期（不触发滞后降级）
    'overrun_tolerance_sec': 4.0,   # 预测超时容忍
    'playback_rate': 1.0,           # 播放倍速（0.5/1.0/1.5/2.0）
    # 前端/表现
    'on_song_markers': False,       # 是否插入【i/n】歌名行（默认不插，保持无感；开启时也遵守 append-only）
    'gap_markers': False,
    # 调试/强制
    'tier': None,                   # 强制初始模式：full / fast / survival
    'emergency': False,             # 强制元数据极简模式
    'runner_interval_sec': 0.012,
    # W44：分段级 LLM 找词辅助（按用户拍板默认开启；关闭行为与旧版完全一致）。
    # 介入范围：仅在长混剪/合集「识曲取词失败」或「对齐降级」两处兜底触发（不干预正常已对齐分段），
    # 每首（长视频）最多 6 段、累计墙钟 ≤240s；模型由 llm_lyric_bridge 的模型 skill profile 决定
    # （本地 9B → 4B → 在线 DeepSeek/Ling → 匿名兜底，参数/超时/候选数各不相同）。
    'llm_assist': {
        'enabled': True,              # 总开关：W44 起默认开启；可在 ui/调用方传 {'enabled': False} 关闭
        'provider': None,             # None/auto 由桥接按可用性自选；也可指定 local_qwen35_9b / online_deepseek 等
        'min_asr_lines': 5,           # 分段 ASR 行数低于该值不调用 LLM（证据太少宁可走原降级）
        'timeout_sec': None,          # None：由模型 skill profile 决定（本地 120s / 在线 45s / 匿名 50s）
        'budget_sec': 240.0,          # 每首（长视频）累计 LLM 墙钟预算（秒）；<=0 表示不限
        'max_tokens': None,           # None：由模型 skill profile 决定（索引摘句 192~512）
        'max_segments': 6,            # 每个长视频最多介入的分段数
        'on_identify_failed': True,   # 触发位①：识曲+取词失败回退时尝试
        'on_align_degraded': True,    # 触发位②：对齐失败/降级回退时尝试
        'min_accepted_lines': 2,      # 护栏 accepted 行数下限（护栏通过门槛）
    },
    # W53：长视频/串烧/混剪「简介+评论区歌名信息 → LLM 分析 + ASR 多证据 → 歌名顺序与时间轴」工作流（默认开启）。
    # 介入范围：歌单初始化 + 已有 ASR 缓存载入之后，仅增强/补全（缺时间轴时用元数据+LLM+ASR 定时间轴；缺歌名时补有序歌单），
    # 绝不覆盖显式时间轴、不删除既有可用分段；LLM 失败/超时/非法 JSON/护栏拒绝 → 静默回退原逻辑。
    # 关闭：{'enabled': False} 或环境变量 BM_LONGMIX_META_SONGID=0。
    'meta_songid': {
        'enabled': True,
        'min_duration': 420.0,       # 长视频触发阈值（秒）；串烧/混剪/显式标记可提前触发
        'llm_timeout_sec': 18.0,     # 本地 1B 分析墙钟上限（超时静默回退）
        'comment_timeout_sec': 6.0,  # 评论区只读请求墙钟上限
        'max_comments': 20,          # W55：含时间戳歌单的热评可能排 10 名外，扩到 20 条并优先歌单评论
    },
    # W91 长串烧歌词取舍模式（可配置回退；也可用环境变量 BM_LONGMIX_LYRIC_MODE 覆盖；改后需 force 重新生成长混剪歌词才生效）：
    #   'excerpt'（默认）= 人声证据裁剪 sung_excerpt（W85 起 + W87 放宽阈值后的生产行为：只留真唱原词句并逐句锚定，召回/对位最好）；
    #   'full'           = 旧版（W85 之前）survival_hint 行为：整首原词在段内做 ASR 拟合铺满（行数最多，但部分句为比例定位/含未唱句）。
    'lyric_mode': '',
    # W93-C：ordered（评论区/简介歌单，无时间轴）→ LLM+ASR 定序升级为估计时间轴。
    # 仅在拿到 ≥3 个候选歌名 + ≥8 行 ASR 证据且融合置信度达标时才升级（否则保持旧 ordered 行为零回归）。
    'ordered_llm_refine': True,
    # W110：P1-1 低质 ASR 质量闸 + P1-2 初始化提速
    'clip_min_orig_ratio': 0.35,     # clip 工作流原词命中占比低于该值（大量裸 ASR 兜底）→ 不直接收工，回退完整长混流程
    'clip_min_lines': 8,             # clip 产出达到该行数才启用原词占比闸（极短输出交给收尾质量闸判断）
    'platform_sub_fallback': True,   # 收尾时若裸 ASR 行占比过高，且 B 站原声字幕通过时间轴/语种核验 → 改采平台字幕
    'platform_sub_asr_ratio': 0.4,   # 裸 ASR 行占比阈值（>=50% 才触发平台字幕兜底）
    'ordered_llm_timeout_sec': 12.0, # ordered 歌单 LLM 定序单次超时上限（原 150s，防慢本地模型串行卡死初始化）
}

_MIX_TITLE_RE = re.compile(
    r'串烧|连唱|联唱|串曲|狂串|合集|合辑|组曲|混剪|多首|拼盘|歌曲集|精选集|多专辑|专辑连播|整张专辑|整专|'
    r'メドレー|medley|non[\s\-]?stop|连播', re.I)
_MIX_WORD_STRIP_RE = re.compile(
    r'20\d{2}年?|最新|热门|经典|怀旧|超燃|超清|无损|高音质|车载|抖音|流行|华语|粤语|国语|欧美|日韩|神曲|'
    r'歌曲|音乐|金曲|老歌|回忆|珍藏|精选|合集|合辑|串烧|连唱|联唱|串曲|狂串|组曲|混剪|多首|拼盘|歌曲集|'
    r'多专辑|专辑连播|整张专辑|整专|连播|完整版|高清|4K|MV|Live|live|现场|版', re.I)
_GENERIC_NAME_SET = {
    '串烧', '合集', '合辑', '连唱', '联唱', '串曲', '狂串', '组曲', '混剪', '多首', '拼盘', '歌曲', '音乐', '金曲',
    '经典', '怀旧', '回忆', '流行', '热门', '车载', '抖音', '神曲', '精选', '珍藏', '老歌', '华语', '粤语', '国语',
    '欧美', '日韩', '完整版', '串烧版', '合集版', '连唱版', '无损', '高音质', '超清', '高清', 'live', '现场', 'mv',
    'bgm', 'medley', 'メドレー', '多专辑', '专辑连播', '整专', '整张专辑', '歌曲串烧', '经典歌曲', '怀旧金曲',
    '热门歌曲', '抖音热歌', '车载音乐', '无损音乐', '音乐合集',
}
_CREDIT_RE = re.compile(
    r'^(?:作词|作曲|编曲|词曲|制作|制作人|混音|母带|录音|录音师|和声|监制|出品|发行|统筹|企划|宣推|吉他|贝斯|鼓|'
    r'键盘|钢琴|笛子|二胡|古筝|OP|SP)\s*[:：]|'
    r'.*(?:本字幕由|AI语音识别|AI技术生成|智能字幕由|字幕志愿者|感谢.*字幕|请订阅|点赞.*关注).*$', re.I)
# W79-LongMix：结构式制作名单增强判定（真实 1689 行 35/35 命中、0 误伤；保留「吉他声/许可」等真唱词）
_CREDIT_ROLE_EXT_RE = re.compile(
    r'原唱|原曲|翻唱|填词|作词|作曲|谱曲|词曲|编曲|制作|音乐总监|音响总监|舞台总监|总监|监制|监棚|录音棚|录音室|录音师|'
    r'出品|发行|混音|母带|录音|音频编辑|打击乐|弹拨儿|和音|合音|和声|PGM|Program|Programming|'
    r'吉他|贝斯|鼓|键盘|钢琴|弦乐|笛子|二胡|古筝|统筹|企划|宣推|宣传|舞美|舞蹈|灯光|摄影|主唱|'
    r'艺人经纪|厂牌|专辑介绍|特别支持|特别鸣谢|鸣谢|字幕|翻译|版权|未经许可|许可|调教|故事背景|'
    r'封面|素材|模板|作者|名称|校对|剪辑|后期|策划|出品方|出品人|来源|出处|声明|'
    r'OP|SP|Lyrics?|Composer|Arranger|Producer|Mixed|Mastered', re.I)
_CREDIT_PREFIX_RE = re.compile(r'^\s*([^：:，,。！？!?、；;]{1,28})\s*[:：]\s*(\S.*)$')


def _is_credit_line_enh(txt):
    t = str(txt or '').strip()
    if not t:
        return True
    m = _CREDIT_PREFIX_RE.match(t)
    if m and (_CREDIT_ROLE_EXT_RE.search(m.group(1))
              or re.fullmatch(r'[A-Za-z][A-Za-z0-9 /&._\-]{0,24}', m.group(1))):
        return True
    return bool(re.search(r'(?:本字幕由|AI语音识别|AI技术生成|未经著作权人许可|all rights reserved|'
                          r'本(?:音乐)?作品.*(?:授权|著作权|版权)|正版授权|词曲著作权|未经授权|请勿.{0,6}翻唱|授权.{0,4}平台|'
                          r'字幕(?:製作|制作)人?|字幕[:：]|封面[:：]|素材來源|素材来源|模板[:：])', t, re.I))


_JUNK_TRACK_RE = re.compile(
    r'开车|学习|洗澡|睡觉|爬坡|必备|无损|Hi-Res|收藏|车载|高音质|完整版|清单|列表|播放列表|歌单|'
    r'超长|时长|分集|分P|合集|精选版|可后台播放|MP3|playlist|mix set', re.I)
# W86：评论区机器人/口嗨/元信息行（如「@AI识片酱 视频总结」「作者：xxx」「迟到的儿童节快乐！！」）
_JUNK_TRACK_META_RE = re.compile(
    r'@|总结一下|视频总结|全文总结|听歌识曲|提取图片|笑点解析|课代表|传送门|本家|请标注|壁纸文件|手机/PC|'
    r'迟到的(?:儿童节|祝福|打卡|问候|来|一句)|神了|封神|佩服|铁人大军|工具人|程序员|小助理|识片酱|沈阳美食家|StarZ|星崽|木几萌|'
    r'^\s*歌词\s*[:：]|歌词\s*[:：]\s*$|^\s*作\s*者\s*[:：]|^\s*名称\s*[:：]|^\s*封面|^\s*素材|^\s*模板|'
    r'！{2,}|！\?|\?{2,}…{2,}|歌单模板|素材来源|背景素材|'
    # W92：弹幕吐槽型伪歌名（评论区歌单），防止拿吐槽当歌名去选源（选源必失败→段级塌方）
    r'没看懂|横线|歌好多|好像还听过|这是啥歌|什么情况|刷到|路人|弹幕|'
    r'听过\s*$|什么歌|啥歌|哪首|求.{0,4}歌名', re.I)


# W106：简介/评论区/标题解析出的样板句（「🎤歌手：群星」「*【如有侵权」「告知会立即删除」…）不是歌名
_SAMPLE_BOILERPLATE_RE = re.compile(
    r'群星|如有侵权|侵删|立即删除|联系删除|告知.{0,4}删|删除\s*[】\]）)]|转载|搬运|原作者|原出处|'r'歌手\s*[:：]|作词\s*[:：]|作曲\s*[:：]|编曲\s*[:：]|制作人?\s*[:：]|混音\s*[:：]|母带\s*[:：]|'r'🎤|★|☆|^[\s\*＊#\-—_=~～【\[]+$|'r'(?:记得|请|欢迎|别忘了).{0,6}(?:关注|点赞|投币|收藏|三连)|一键三连|点赞|投币|收藏|关注|'r'歌曲版权|版权归|音乐版权|封面来源|素材来源|背景音乐|歌单整理|整理不易|'r'未经(?:授权|允许)|禁止转载|仅供(?:个人)?(?:学习|欣赏|试听)|此(?:视频|歌曲)仅供|'r'本(?:视频|歌曲).{0,8}(?:版权|归属|来源)|来源\s*[:：]|出品\s*[:：]|'r'^[\s\*＊].{0,12}删除\s*$|^\s*(?:PS|P\.S\.?|注|备注|声明|Tips?)\s*[:：]', re.I)


def _is_junk_track_name(nm):
    t = str(nm or '').strip()
    if not t or len(t) > 32:
        return True
    if _JUNK_TRACK_RE.search(t) or _JUNK_TRACK_META_RE.search(t):
        return True
    if _SAMPLE_BOILERPLATE_RE.search(t):
        return True
    return False


_NOISE_LINE_RE = re.compile(r'^[\W_♪♫~～.…。、・\-—]+$')


# ============================================================================
# 一、基础工具（纯函数）
# ============================================================================
def _fnum(v, default=0.0):
    try:
        return float(v)
    except Exception:
        return default


def _duration_of(item):
    item = item or {}
    try:
        _kp = int(item.get('pages_count') or 0)
    except Exception:
        _kp = 0
    # 多P合集的 total_duration 是整个合集时长，绝不能当当前分P时长（否则单曲分P会被判成长视频）
    _keys = ('page_duration', 'duration', 'dur') if _kp > 1 else ('page_duration', 'duration', 'dur', 'total_duration')
    for k in _keys:
        v = item.get(k)
        if v is None or v == '':
            continue
        if isinstance(v, str) and ':' in v:
            try:
                parts = [float(x) for x in v.split(':')]
                s = 0.0
                for p in parts:
                    s = s * 60.0 + p
                if s > 0:
                    return s
            except Exception:
                pass
        else:
            f = _fnum(v, 0.0)
            if f > 0:
                return f
    return 0.0


def _item_key(item):
    return str((item or {}).get('key') or (item or {}).get('bvid') or '')


def norm_text(s):
    """歌词比对归一化：仅保留字母/数字/汉字/假名，小写。"""
    return ''.join(ch.lower() for ch in str(s or '') if ch.isalnum())


def _text_sim_loose(a, b):
    a = str(a or '')
    b = str(b or '')
    if not a or not b:
        return 0.0
    if a == b or a in b or b in a:
        return min(len(a), len(b)) / max(len(a), len(b))
    la, lb = len(a), len(b)
    if la / lb < 0.4 or la / lb > 2.5:
        return 0.0
    import difflib as _dl
    return _dl.SequenceMatcher(None, a, b).ratio()


def _line_t(line):
    if isinstance(line, dict):
        return _fnum(line.get('t', line.get('time', 0.0)), -1.0)
    try:
        return float(line[0])
    except Exception:
        return -1.0


def _line_text(line):
    if isinstance(line, dict):
        return str(line.get('text') or line.get('txt') or '').strip()
    try:
        return str(line[1] or '').strip()
    except Exception:
        return ''


def _line_given_end(line):
    if isinstance(line, dict):
        if line.get('end') is not None:
            return _fnum(line.get('end'), 0.0)
        return 0.0
    try:
        if len(line) >= 3 and line[2] is not None:
            return float(line[2])
    except Exception:
        pass
    return 0.0


def _est_line_dur(text):
    n = len(norm_text(text))
    return max(1.2, min(6.0, 0.9 + 0.20 * n))


def line_end(line, next_t=None):
    """估计一句人声的结束时间：优先显式第三列/字典 end；否则按字数估计并受下一句约束。"""
    t = _line_t(line)
    if t < 0:
        return 0.0
    e = _line_given_end(line)
    if e > t + 0.05:
        end = e
    else:
        end = t + _est_line_dur(_line_text(line))
    if next_t is not None and next_t > t + 0.05:
        end = min(end, next_t - 0.05)
    return end


def _valid_lyric_text(txt):
    s = str(txt or '').strip()
    if not s:
        return False
    if len(norm_text(s)) < 1:
        return False
    if _NOISE_LINE_RE.match(s):
        return False
    if _CREDIT_RE.match(s) or _is_credit_line_enh(s):
        return False
    return True


def _clean_candidate_lines(lines):
    """规整原词候选行：[[t, text], ...] 升序去重。"""
    out = []
    seen = set()
    for x in (lines or []):
        t = _line_t(x)
        txt = _line_text(x)
        if t < 0 or not txt or _is_credit_line_enh(txt):
            continue
        key = (round(t, 2), txt)
        if key in seen:
            continue
        seen.add(key)
        out.append([round(float(t), 2), txt])
    out.sort(key=lambda r: (r[0], r[1]))
    try:
        import lyrics as _lyr_c
        out = _lyr_c._clean_credit_lines(out)
    except Exception:
        pass
    return out


def _compact_fit_info(info):
    if not isinstance(info, dict):
        return {}
    keys = ('matched', 'matched_count', 'pairs', 'total', 'ratio', 'match_ratio', 'scale', 'offset',
            'degraded', 'asr_filled', 'first_matched_t', 'last_matched_t', 'asr_lines', 'cand_lines',
            'error', 'mode', 'asr_only', 'source', 'low_confidence', 'interpolated')
    out = {}
    for k in keys:
        if k in info:
            v = info.get(k)
            if isinstance(v, (int, float, str, bool)) or v is None:
                out[k] = round(v, 4) if isinstance(v, float) else v
    return out


# ============================================================================
# 二、触发判定与标题歌单解析
# ============================================================================
def _clean_track_name(s):
    t = html.unescape(str(s or '')).replace('\u2028', ' ').replace('\u2029', ' ').strip()
    t = re.sub(r'^[\s\-–—|：:、·.~～]+', '', t)
    t = re.sub(r'^\d{1,3}\s*[.、)）:：]\s*', '', t)
    t = re.sub(r'[（(〔\[][^）)〕\]]{0,24}(?:cover|翻唱|原唱|live|现场|版|mv|官方|歌词)[^）)〕\]]{0,12}[）)〕\]]', '', t, flags=re.I)
    t = t.strip('《》「」『』【】[]()（） \t\r\n-_|、，。.~～!！?？"\'“”‘’')
    t = re.sub(r'\s+', ' ', t).strip()
    # W24：「歌手 - 歌名」不能按 40 字一刀切截断（否则多人作曲者长名把后半段歌名切没）。
    # 含横杠两段时优先保留完整歌名段，超长时压缩前段歌手/备注，总长放宽到 80。
    parts = [p.strip() for p in re.split(r'\s+[-–—]\s+', t) if p.strip()]
    if len(parts) >= 2:
        t = '%s - %s' % (parts[0], parts[-1]) if len(parts) == 2 else ' - '.join(parts)
        if len(t) > 80:
            song_part = parts[-1][:48].strip()
            head = ' / '.join(parts[:-1])[:30].strip(' ,，、')
            t = ('%s - %s' % (head, song_part)).strip(' -') if head else song_part
        return t[:80].strip()
    return t[:40].strip()


def _is_generic_track_name(name):
    if _is_junk_track_name(name):
        return True
    n = norm_text(name)
    if not n or len(n) < 1:
        return True
    if n in {norm_text(x) for x in _GENERIC_NAME_SET}:
        return True
    # 仅由泛化词/数字组成
    rest = n
    for w in ('串烧', '合集', '合辑', '连唱', '联唱', '串曲', '狂串', '组曲', '混剪', '多首', '拼盘', '歌曲', '音乐',
              '金曲', '经典', '怀旧', '回忆', '流行', '热门', '车载', '抖音', '神曲', '精选', '珍藏', '老歌', '华语',
              '粤语', '国语', '欧美', '日韩', '完整版', '无损', '高音质', '超清', '高清', '现场', '多专辑', '专辑连播',
              '整专', '连播', '版'):
        rest = rest.replace(w, '')
    rest = re.sub(r'\d+', '', rest)
    return len(rest) < 1


def parse_title_tracklist(title):
    """从串烧/连唱/合集标题解析有序歌单（纯函数）。

    支持：
    - 《A》《B》《C》串烧（书名号列表优先）
    - 【串烧】A / B / C 连唱、A|B|C 合集、A、B、C 多专辑
    - A-B-C 串烧（无其他分隔符时用连字符）
    返回 [] 表示标题没有可用的具体歌名（如「多首经典歌曲串烧」「40分钟热门歌曲连唱」）。
    """
    t = str(title or '').strip()
    if not t:
        return []
    if not _MIX_TITLE_RE.search(t):
        return []
    names = []
    groups = re.findall(r'《([^《》]{1,40})》', t)
    if len(groups) >= 2:
        names = groups
    else:
        s = re.sub(
            r'[【\[（(]\s*(?:串烧|连唱|合集|联唱|完整版|高音质|无损|4K|高清|超清|MV|Live|live|现场|DJ|精选|经典|'
            r'超燃|怀旧|热门|歌曲|音乐|串烧版|合集版|纯享|歌词版?|多专辑|整专|连播)\s*[】\]）)]', ' ', t)
        # 去掉单独的串烧/合集等标记词与年份/宣传词
        s = _MIX_TITLE_RE.sub(' ', s)
        s2 = _MIX_WORD_STRIP_RE.sub(' ', s)
        if len(norm_text(s2)) >= 2:
            s = s2
        sep = r'\s*(?:[/／|｜+＋、，,])\s*|\s+[-–—]\s+|\s*[xX×]\s+|\s{2,}'
        parts = [p for p in re.split(sep, s) if str(p or '').strip()]
        cand = []
        for p in parts:
            nm = _clean_track_name(p)
            if nm and not _is_generic_track_name(nm):
                cand.append(nm)
        if len(cand) < 2:
            # 标题里 A-B-C 串烧（无空格连字符），仅在出现 >=2 个连字符时尝试
            if len(re.findall(r'[-－—–]', s)) >= 2:
                parts2 = re.split(r'\s*[-－—–]\s*', s)
                cand2 = []
                for p in parts2:
                    nm = _clean_track_name(p)
                    if nm and not _is_generic_track_name(nm):
                        cand2.append(nm)
                if len(cand2) >= 2:
                    cand = cand2
        # 若某个候选里仍夹着 A-B-C 形式（>=2 个连字符），展开成多首
        expanded = []
        for nm in cand:
            if len(re.findall(r'[-－—–]', nm)) >= 2:
                subs = []
                for p in re.split(r'\s*[-－—–]\s*', nm):
                    sp = _clean_track_name(p)
                    if sp and not _is_generic_track_name(sp):
                        subs.append(sp)
                if len(subs) >= 2:
                    expanded.extend(subs)
                    continue
            expanded.append(nm)
        cand = expanded
        if len(parts) >= 2 or len(cand) >= 2:
            # 原始文本含分隔符：避免把整句当歌名
            if len(cand) < 2 and len(parts) == 1:
                cand = []
        names = cand
    out, seen = [], set()
    for n in names:
        nm = _clean_track_name(n)
        if not nm or _is_generic_track_name(nm):
            continue
        k = norm_text(nm)
        if k in seen:
            continue
        seen.add(k)
        out.append(nm)
    return out if len(out) >= 2 else []


_TITLE_NAMES_RE = re.compile(r'串烧|连唱|合集|组曲|多专辑|专辑连播|整张专辑|整专|メドレー|medley', re.I)


_DESC_TRACK_STRIP_RE = re.compile(r'^\s*(?:\d{1,2}:\d{2}(?::\d{2})?|P\d{1,2}|\d{1,3}\s*[\.、\)）])\s*[-–—:：]?\s*')
_DESC_TRACK_BAD_RE = re.compile(r'[，。！？；：、~～…（）()【】\[\]「」『』“”"\'|｜/\\—–#@,]')
_DESC_TRACK_TAIL_RE = re.compile(r'[了的吗呢吧啊呀哦嘛啦哈咯哟]$')
_DESC_TRACK_WORD_RE = re.compile(r'歌单|合集|串烧|关注|点赞|三连|视频|原曲|翻唱|伴奏|声明|字幕|剪辑|调音')


def _desc_track_name_ok(seg):
    """简介里的某一段是否像「歌名」（W87b：防止把创作随笔/免责声明当歌单曲目）。"""
    s = str(seg or '').strip()
    if not s:
        return False
    s = _DESC_TRACK_STRIP_RE.sub('', s, count=1).strip(' -·,，。;；')
    if ' - ' in s:
        _a, _b = s.split(' - ', 1)
        _a = _a.strip()
        _b = _b.strip()
        if not _a or not _b:
            return False
        if _DESC_TRACK_BAD_RE.search(_a) or _DESC_TRACK_BAD_RE.search(_b):
            return False
        if len(_a) > 16 or len(_b) > 20:
            return False
        s = _a + _b
    if not (2 <= len(s) <= 16):
        return False
    if _DESC_TRACK_BAD_RE.search(s):
        return False
    if _DESC_TRACK_TAIL_RE.search(s):
        return False
    if _DESC_TRACK_WORD_RE.search(s):
        return False
    return True


def is_long_mix_candidate(item, config=None):
    """接入判定：该视频是否应走「动态拼接歌词」而不是单曲歌词流程（纯函数，不触发任何 IO）。

    返回 {'use': bool, 'signals': [...], 'reason': str, 'title_names': [...]}。
    注意：长视频（>= min_duration）也会返回 use=True，即使只有一首歌 —— 调度器对单曲同样按
    「先出首曲、后台提前对齐」的渐进方式工作，只是不会触发多段切歌。
    """
    cfg = dict(DEFAULT_CONFIG)
    if isinstance(config, dict):
        cfg.update(config)
    item = item or {}
    title = str(item.get('title') or '')
    dur = _duration_of(item)
    try:
        _pc = int(item.get('pages_count') or 0)
        _pn = int(item.get('page') or 1)
    except Exception:
        _pc, _pn = 0, 1
    if _pc > 1 and _pn >= 1:
        _main_t = str(item.get('main_title') or item.get('search_title') or '').strip()
        _part_t = str(item.get('part') or item.get('part_title') or '').strip()
        # 多P合集的单个分P = 一首独立歌：title 若等于合集标题（旧数据/前端覆写）改用分P标题判定
        if _part_t and _main_t and title.strip() == _main_t:
            title = _part_t
    signals = []
    if _MIX_TITLE_RE.search(title):
        signals.append('title_mix')
    if item.get('multi_song'):
        signals.append('multi_song')
    if item.get('long_mix') or item.get('force_long_mix'):
        signals.append('explicit')
    if item.get('long_mix_timed') or item.get('long_mix_names') or item.get('tracklist'):
        signals.append('explicit_playlist')
    tnames = parse_title_tracklist(title)
    if tnames:
        signals.append('title_tracklist_%d' % len(tnames))
    # W83：标题被本地文件/导入覆盖成 lv_0_xxx 时，简介常用「歌A/歌B/歌C」列出多首串烧曲目；
    # 识别简介多曲目（>=4首）并作为强长混音信号，避免 13 分钟串烧误走单曲/B站AI字幕。
    _desc_names = []
    try:
        _desc = str(item.get('desc') or '')
        # W87b：《天下》191s 单曲被 UP 主创作随笔（含逗号/波浪号/括号的句子）误当 9 首曲目 → 长混剪。
        # ① 只收「像歌名」的段（无句读/括号/破折号、长度 2~16、非“了/的/吗”结尾、非声明词）；② 时长 <420s 不靠简介歌单入长混剪。
        if _desc and len(_desc) <= 1200 and (dur <= 0 or dur >= 420.0):
            _desc_clean = re.sub(r'https?://\S+|BV[0-9A-Za-z]{10}', ' ', _desc)
            for _seg in re.split(r'\s*[/／|｜]\s*|\n+', _desc_clean):
                if _desc_track_name_ok(_seg):
                    _desc_names.append(_seg.strip(' -·,，。;；'))
            # 去重
            _seen_dn = set(); _dn2 = []
            for _n in _desc_names:
                if _n not in _seen_dn: _seen_dn.add(_n); _dn2.append(_n)
            _desc_names = _dn2 if len(_dn2) >= 4 else []
    except Exception:
        _desc_names = []
    if _desc_names:
        signals.append('desc_tracklist_%d' % len(_desc_names))
    if dur > 0 and dur >= float(cfg['min_duration']):
        signals.append('duration_%ds' % int(dur))
    use = bool(('title_mix' in signals) or ('multi_song' in signals) or ('explicit' in signals) or
               ('explicit_playlist' in signals) or any(str(x).startswith('desc_tracklist') for x in signals) or tnames or
               (dur > 0 and dur >= float(cfg['min_duration'])))
    if use:
        if any(str(x).startswith('desc_tracklist') for x in signals):
            reason = '简介歌单解析出多首曲目（%s）' % [x for x in signals if str(x).startswith('desc_tracklist')][0]
        elif 'title_mix' in signals:
            reason = '标题含串烧/连唱/合集/混剪/多专辑特征'
        elif 'explicit' in signals:
            reason = '显式指定使用长混剪动态拼接'
        elif 'explicit_playlist' in signals:
            reason = '带显式歌单/时间戳目录'
        elif tnames:
            reason = '标题解析出有序歌单（%d 首）' % len(tnames)
        elif 'multi_song' in signals:
            reason = '标记为多曲视频'
        else:
            reason = '长视频（%d 秒 >= %d 秒），按渐进式动态拼接处理' % (int(dur), int(cfg['min_duration']))
    else:
        reason = '非长混剪目标视频'
    return {'use': use, 'signals': signals, 'reason': reason, 'title_names': tnames}


# ============================================================================
# 三、静音切分 / 在线分段（纯函数）
# ============================================================================
def detect_silence_gaps(lines, min_gap=6.0, start=0.0, end=None, min_lines_before=1, min_lines_after=1):
    """从 ASR 行时间轴检测可切歌的静音间隔（纯函数）。

    返回 [{'prev_end', 'next_t', 'gap', 'cut'}, ...]，cut 为建议的换歌切点。
    """
    rows = []
    for x in (lines or []):
        t = _line_t(x)
        txt = _line_text(x)
        if t < 0 or not txt:
            continue
        if start is not None and t < start - 0.05:
            continue
        if end is not None and t > end + 0.05:
            continue
        rows.append((t, x, txt))
    rows.sort(key=lambda r: r[0])
    if len(rows) < 2:
        return []
    gaps = []
    for i in range(len(rows) - 1):
        t_i, x_i, _ = rows[i]
        t_n = rows[i + 1][0]
        prev_end = line_end(x_i, t_n)
        gap = t_n - prev_end
        if gap < float(min_gap):
            continue
        before = i + 1
        after = len(rows) - (i + 1)
        if before < min_lines_before or after < min_lines_after:
            continue
        cut = max(prev_end + 0.2, t_n - 0.5)
        cut = min(cut, t_n - 0.05)
        gaps.append({'prev_end': round(prev_end, 2), 'next_t': round(t_n, 2),
                     'gap': round(gap, 2), 'cut': round(cut, 2),
                     'line_idx': i})
    return gaps


def cluster_asr_lines(lines, rs, re_, dur, cfg=None):
    """在线分段核心（纯函数）：把一段 ASR 行按静音间隔聚成若干首歌的边界。

    参数：
      lines: ASR 行（全局时间）[[t, text] 或 [t, text, end]]
      rs, re_: 已识别的连续区间 [rs, re]（全局时间）
      dur: 视频总时长
      cfg: 配置覆盖

    返回 [{'start', 'end', 'sealed', 'lines_n', 'first_t', 'last_t'}, ...]：
      - 非末尾簇：sealed=True，end=切点（静音中点偏向下一首首句前 0.5s）；
      - 末尾簇：若 re 已覆盖到视频末尾则 sealed=True, end=dur；否则 sealed=False, end=re（开放尾段，随 ASR 推进扩展）；
      - 过短簇（< min_song_sec）与相邻簇合并，合并后不超过 max_song_sec。
    """
    c = dict(DEFAULT_CONFIG)
    if isinstance(cfg, dict):
        c.update(cfg)
    min_gap = float(c['silence_min_gap'])
    min_song = float(c['min_song_sec'])
    max_song = float(c['max_song_sec'])
    rows = []
    for x in (lines or []):
        t = _line_t(x)
        txt = _line_text(x)
        if t < 0 or not txt:
            continue
        if t < rs - 0.25 or t > re_ + 0.25:
            continue
        rows.append((t, x))
    rows.sort(key=lambda r: r[0])
    if not rows:
        return []
    # 1) 原始聚类：按实际静音阈值切
    raw = []
    for i, (t, x) in enumerate(rows):
        nxt_t = rows[i + 1][0] if i + 1 < len(rows) else None
        # 下一句若很近才是句间约束，过远时按字数估计
        e = line_end(x, nxt_t if (nxt_t is not None and nxt_t - t < 12.0) else None)
        e = max(e, t + 0.4)
        if not raw:
            raw.append({'first_t': t, 'last_end': e, 'lines': [x]})
            continue
        prev = raw[-1]
        gap = t - prev['last_end']
        if gap >= min_gap:
            raw.append({'first_t': t, 'last_end': e, 'lines': [x]})
        else:
            prev['last_end'] = max(prev['last_end'], e)
            prev['lines'].append(x)
    # 2) 合并过短簇（并入更近的一侧，跨度不超过 max_song_sec）
    # 注意：末尾「开放短簇」是下一首刚露出的开头（当前区间还没识别完），绝不能并回上一首。
    changed = True
    while changed and len(raw) > 1:
        changed = False
        for i, cl in enumerate(raw):
            span = cl['last_end'] - cl['first_t']
            if span >= min_song:
                continue
            # 只合并「夹在中间」的短簇；首/尾短簇可能是片头/片尾/下一首刚露出的开头，保留为独立片段
            if i == 0 or i == len(raw) - 1:
                continue
            # 选并入后跨度更小的邻簇
            choices = []
            if i > 0:
                merged = raw[i - 1]['last_end'] - raw[i - 1]['first_t']
                merged = max(merged, cl['last_end'] - raw[i - 1]['first_t'])
                choices.append((merged, i - 1, 'prev'))
            if i + 1 < len(raw):
                merged = raw[i + 1]['last_end'] - cl['first_t']
                choices.append((merged, i, 'next'))
            choices.sort(key=lambda z: z[0])
            for merged_span, target_idx, kind in choices:
                if merged_span <= max_song:
                    if kind == 'prev':
                        raw[i - 1]['last_end'] = max(raw[i - 1]['last_end'], cl['last_end'])
                        raw[i - 1]['lines'].extend(cl['lines'])
                        raw.pop(i)
                    else:
                        raw[i + 1]['first_t'] = cl['first_t']
                        raw[i + 1]['last_end'] = max(raw[i + 1]['last_end'], raw[i]['last_end'])
                        raw[i + 1]['lines'] = cl['lines'] + raw[i + 1]['lines']
                        raw.pop(i)
                    changed = True
                    break
            if changed:
                break
    # 3) 生成边界
    out = []
    n = len(raw)
    first_start = max(0.0, raw[0]['first_t'] - float(c['boundary_lead']))
    cur_start = round(first_start, 2)
    for i, cl in enumerate(raw):
        n_lines = len(cl['lines'])
        if i < n - 1:
            nxt_first = raw[i + 1]['first_t']
            cut = max(cl['last_end'] + 0.2, nxt_first - float(c['boundary_trail']))
            cut = min(cut, nxt_first - 0.05)
            cut = max(cut, cur_start + 0.5)
            out.append({'start': round(cur_start, 2), 'end': round(cut, 2), 'sealed': True,
                        'lines_n': n_lines, 'first_t': round(cl['first_t'], 2),
                        'last_t': round(cl['last_end'], 2)})
            cur_start = round(cut, 2)
        else:
            sealed = bool(re_ >= float(dur) - 0.6)
            end = round(float(dur), 2) if sealed else round(max(re_, cl['last_end']), 2)
            end = max(end, cur_start + 0.5)
            out.append({'start': round(cur_start, 2), 'end': round(end, 2), 'sealed': sealed,
                        'lines_n': n_lines, 'first_t': round(cl['first_t'], 2),
                        'last_t': round(cl['last_end'], 2)})
    return out


def build_timed_segments(timed, dur, cfg=None):
    """由带时间戳目录 [[t, name], ...] 生成固定分段（纯函数）。

    首段之前若 >2s 生成一个 intro 预卷段（skipped，不输出歌词）；各段 [t_i, t_{i+1})，末段到 dur。
    """
    c = dict(DEFAULT_CONFIG)
    if isinstance(cfg, dict):
        c.update(cfg)
    dur = max(0.0, _fnum(dur, 0.0))
    rows = []
    for x in (timed or []):
        try:
            if isinstance(x, dict):
                t = _fnum(x.get('start', x.get('t', 0.0)), -1.0)
                name = str(x.get('name') or x.get('title') or '').strip()
            else:
                t = _fnum(x[0], -1.0)
                name = str(x[1] if len(x) > 1 else '').strip()
        except Exception:
            continue
        if t < 0 or t >= dur + 1.0:
            continue
        rows.append((round(float(t), 2), _clean_track_name(name)))
    if len(rows) < 1:
        return []
    rows.sort(key=lambda r: r[0])
    # 去重复时间
    dedup = []
    for t, nm in rows:
        if dedup and abs(t - dedup[-1][0]) < 3.0:
            continue
        dedup.append((t, nm))
    rows = dedup
    out = []
    if rows[0][0] > 2.0:
        out.append({'start': 0.0, 'end': round(rows[0][0], 2), 'sealed': True, 'name_hint': '',
                    'kind': 'intro', 'timed': True, 'status': 'skipped', 'finalized': True})
    for i, (t, nm) in enumerate(rows):
        start = 0.0 if (i == 0 and t <= 2.0) else t
        end = rows[i + 1][0] if i + 1 < len(rows) else dur
        end = min(dur, max(end, start + 1.0))
        if start >= dur - 0.2:
            continue
        out.append({'start': round(float(start), 2), 'end': round(float(end), 2), 'sealed': True,
                    'name_hint': nm, 'kind': 'song', 'timed': True})
    return out


# ============================================================================
# 四、原词→片段对齐（纯函数，供 full/fast 流式/收尾及 survival 探测复用）
# ============================================================================
def _match_pairs(cand, asr_norm, match_sim):
    """贪心单调匹配：为每句 ASR 找候选原词中同序最相似的一句。"""
    by_norm = {}
    for ci, cn in enumerate([norm_text(t) for _, t in cand]):
        if cn:
            by_norm.setdefault(cn, []).append(ci)
    cand_norm = [norm_text(t) for _, t in cand]
    pairs = []
    last_c = -1
    for ai, an in enumerate(asr_norm):
        if len(an) < 2:
            continue
        pick = None
        sim = 0.0
        lst = by_norm.get(an) or []
        if lst:
            cands = [ci for ci in lst if ci > last_c]
            if not cands:
                # 允许副歌重复时回绕到最早的未用同句（但保持单调）
                cands = [ci for ci in lst if ci > last_c]
            if cands:
                pick = cands[0]
                sim = 1.0
        if pick is None:
            best = -1.0
            pick_best = None
            for ci in range(last_c + 1, len(cand)):
                cn = cand_norm[ci]
                if len(cn) < 2:
                    continue
                la, lb = len(an), len(cn)
                if min(la, lb) / float(max(la, lb)) < 0.45:
                    continue
                sm = difflib.SequenceMatcher(None, an, cn, autojunk=False).ratio()
                if sm > best:
                    best, pick_best = sm, ci
            if pick_best is not None and best >= match_sim:
                pick, sim = pick_best, best
        if pick is not None:
            pairs.append({'ci': pick, 'ai': ai, 'sim': round(float(sim), 3)})
            last_c = pick
    return pairs


def _ols_fit(xs, ys, scale_range=(0.80, 1.25), allow_scale=True):
    n = len(xs)
    if n <= 0:
        return 1.0, 0.0
    if n == 1 or not allow_scale:
        scale = 1.0
        offset = sum(ys[i] - scale * xs[i] for i in range(n)) / float(n)
        return scale, offset
    mx = sum(xs) / float(n)
    my = sum(ys) / float(n)
    var = sum((x - mx) ** 2 for x in xs)
    if var < 1e-6:
        return 1.0, my - mx
    cov = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    scale = cov / var
    lo, hi = scale_range
    scale = max(lo, min(hi, scale))
    offset = my - scale * mx
    return scale, offset


def fit_lrc_to_asr(cand_lines, asr_lines, win_start, win_end, opts=None):
    """把一首原词 LRC（本地时间轴）截出/对齐到片段 [win_start, win_end]（全局时间轴）。

    纯函数、零依赖。步骤：
    1) ASR 行与原词行归一化文本单调匹配（支持片段从副歌开始、只唱一段、轻微改词）；
    2) >=2 锚点做线性拟合 g = offset + scale * t_local（容许 0.80~1.25 变速），1 锚点按 1:1 平移；
    3) 仅输出匹配到的原词行 + 两锚点之间的少量漏检插值行；不把片段外的未唱句带进来；
    4) 两锚点之间 ≤2 句的未匹配 ASR 行作为改词/空耳补充；片尾长段未匹配不补（留给连唱拆分/下一首）；
    5) 匹配不足（降级）返回 lines=[] 与 degraded=True，由调用方走 ASR 原句/比例定位降级。

    返回 dict: {lines, matched, total_asr, cand_total, ratio, scale, offset, degraded, asr_filled,
               first_matched_t, last_matched_t, matched_asr_idx, pairs}
    """
    o = {
        'allow_scale': True, 'scale_range': (0.80, 1.25), 'match_sim': 0.62,
        'min_matched': 2, 'min_ratio': 0.30, 'min_line_gap': 0.18,
        'fill_interior_asr': True,
    }
    if isinstance(opts, dict):
        o.update(opts)
    cand = _clean_candidate_lines(cand_lines)
    asr = []
    for x in (asr_lines or []):
        t = _line_t(x)
        txt = _line_text(x)
        if t < 0 or not txt:
            continue
        if t < float(win_start) - 0.6 or t > float(win_end) + 0.6:
            continue
        asr.append((t, txt, x))
    asr.sort(key=lambda r: r[0])
    out = {'lines': [], 'matched': 0, 'total_asr': len(asr), 'cand_total': len(cand),
           'ratio': 0.0, 'scale': 1.0, 'offset': 0.0, 'degraded': True, 'asr_filled': 0,
           'interpolated': 0, 'first_matched_t': None, 'last_matched_t': None,
           'matched_asr_idx': [], 'pairs': []}
    if not cand or not asr:
        return out
    asr_norm = [norm_text(t) for _, t, _ in asr]
    pairs = _match_pairs(cand, asr_norm, float(o['match_sim']))
    asr_valid_n = len([1 for _, t, _ in asr if len(norm_text(t)) >= 2 and _valid_lyric_text(t)])
    if not pairs:
        out['ratio'] = 0.0
        return out
    xs = [cand[p['ci']][0] for p in pairs]
    ys = [asr[p['ai']][0] for p in pairs]
    scale, offset = _ols_fit(xs, ys, tuple(o['scale_range']), bool(o['allow_scale']))
    matched_n = len(pairs)
    ratio = matched_n / float(max(1, min(asr_valid_n or len(asr), len(cand))))
    # 只有 1 句匹配：若 ASR 很短（<=2 句）仍可接受，否则视为不足
    accept = False
    if matched_n >= int(o['min_matched']) and ratio >= float(o['min_ratio']):
        accept = True
    elif matched_n >= 1 and (asr_valid_n <= 2 or matched_n == asr_valid_n) and ratio >= min(0.5, float(o['min_ratio']) + 0.2):
        accept = True
    # 单锚点且候选远多于 ASR（可能只对上同句异曲）：要求至少 2 锚或 ASR 很短
    if matched_n == 1 and len(cand) > 3 and asr_valid_n > 1:
        accept = False
    if not accept:
        out['matched'] = matched_n
        out['ratio'] = round(ratio, 3)
        out['pairs'] = [{'ci': p['ci'], 'ai': p['ai'], 'sim': p['sim']} for p in pairs]
        return out

    # 生成时间与文本
    rows = []  # {'g':, 'txt':, 'src': 'lrc'|'interp'|'asr'}
    matched_ci = {}
    matched_asr = set()
    for p in pairs:
        ci = p['ci']
        g = offset + scale * cand[ci][0]
        matched_ci[ci] = g
        matched_asr.add(p['ai'])
        rows.append({'g': g, 'txt': cand[ci][1], 'src': 'lrc', 'ci': ci})
    # 锚点之间的少量漏检原词插值
    pair_cis = sorted(matched_ci.keys())
    for k in range(len(pair_cis) - 1):
        c0, c1 = pair_cis[k], pair_cis[k + 1]
        if c1 - c0 <= 1 or c1 - c0 > 3:
            continue
        g0, g1 = matched_ci[c0], matched_ci[c1]
        if not (0.0 <= g0 < g1) or (g1 - g0) > 40.0:
            continue
        for ci in range(c0 + 1, c1):
            txt = cand[ci][1]
            if not _valid_lyric_text(txt):
                continue
            lt0, lt1 = cand[c0][0], cand[c1][0]
            if lt1 - lt0 > 0.05:
                frac = (cand[ci][0] - lt0) / (lt1 - lt0)
            else:
                frac = 0.5
            frac = max(0.12, min(0.88, frac))
            gi = g0 + frac * (g1 - g0)
            rows.append({'g': gi, 'txt': txt, 'src': 'interp', 'ci': ci})
    # 锚点内部（首末匹配之间）的少量改词/空耳 ASR 行补充；尾部/首部不补（防止把下一首带进来）
    filled = 0
    if o.get('fill_interior_asr'):
        first_g = min(matched_ci.values())
        last_g = max(matched_ci.values())
        idxs = sorted(matched_asr)
        for ai, (at, atxt, _) in enumerate(asr):
            if ai in matched_asr:
                continue
            if not _valid_lyric_text(atxt):
                continue
            if at <= first_g + 0.4 or at >= last_g - 0.4:
                continue
            # 位于哪个匹配区间内，且中间未匹配 ASR 连续数 <= 2
            prev_m = None
            next_m = None
            for m in idxs:
                if m < ai:
                    prev_m = m
                elif m > ai and next_m is None:
                    next_m = m
            if prev_m is None or next_m is None:
                continue
            if next_m - prev_m > 4:
                continue
            rows.append({'g': at, 'txt': atxt, 'src': 'asr'})
            filled += 1

    # 窗口过滤 + 排序 + 去重 + 最小间隔
    ws, we = float(win_start), float(win_end)
    lo = ws - 0.35
    hi = we - 0.05 if we > ws else ws
    rows = [r for r in rows if lo <= r['g'] <= hi + 0.25]
    rows.sort(key=lambda r: (r['g'], 0 if r['src'] == 'lrc' else (1 if r['src'] == 'interp' else 2)))
    final = []
    final_src = []
    prev_g = -1e9
    gap = float(o['min_line_gap'])
    for r in rows:
        g = round(max(0.0, r['g']), 2)
        if g > we + 0.3:
            continue
        if prev_g > -1e8 and g < prev_g + gap:
            # 同一时间点冲突：真实唱出的改词 ASR 行优先于「未核验的原词插值行」
            if (r['src'] == 'asr' and final_src and final_src[-1] == 'interp'
                    and abs(final[-1][0] - g) <= 0.9):
                final[-1] = [g, r['txt']]
                final_src[-1] = 'asr'
                prev_g = g
                continue
            # 其余冲突：保留先出现（lrc > interp > asr）；同一原词行不重复
            if r['src'] == 'asr' or r['src'] == 'interp':
                continue
            g = round(prev_g + gap, 2)
            if g > we + 0.25:
                continue
        final.append([g, r['txt']])
        final_src.append(r['src'])
        prev_g = g
    if not final:
        out['matched'] = matched_n
        out['ratio'] = round(ratio, 3)
        return out
    out.update({
        'lines': final,
        'matched': matched_n,
        'ratio': round(ratio, 3),
        'scale': round(scale, 4),
        'offset': round(offset, 3),
        'degraded': False,
        'asr_filled': filled,
        'first_matched_t': round(min(matched_ci.values()), 2),
        'last_matched_t': round(max(matched_ci.values()), 2),
        'matched_asr_idx': sorted(matched_asr),
        'pairs': [{'ci': p['ci'], 'ai': p['ai'], 'sim': p['sim']} for p in pairs],
    })
    return out


def clean_asr_lines(asr_lines, win_start, win_end, opts=None):
    """ASR 原句兜底：清洗后按时序输出（去制作人名单/噪声/过密重复）。纯函数。"""
    o = {'min_line_gap': 0.2}
    if isinstance(opts, dict):
        o.update(opts)
    ws, we = float(win_start), float(win_end)
    rows = []
    for x in (asr_lines or []):
        t = _line_t(x)
        txt = _line_text(x).strip()
        if t < ws - 0.25 or t > we + 0.1:
            continue
        if not _valid_lyric_text(txt):
            continue
        rows.append((max(0.0, t), re.sub(r'\s+', ' ', txt)))
    rows.sort(key=lambda r: r[0])
    out = []
    prev_t = -1e9
    prev_txt = ''
    for t, txt in rows:
        if t < prev_t + float(o['min_line_gap']):
            continue
        nt = norm_text(txt)
        if nt and nt == prev_txt and t - prev_t < 8.0:
            continue
        out.append([round(t, 2), txt])
        prev_t = t
        prev_txt = nt
    return out


def merge_append_only(existing, new_lines, min_line_gap=0.18, dur=0.0):
    """把新算出的行合并进已有歌词：已存在的行永不修改/删除，只插入新时间点（纯函数）。

    返回 (merged_lines, added_lines)。
    """
    merged = [list(x) for x in (existing or [])]
    times = [float(x[0]) for x in merged]
    added = []
    cand = []
    for x in (new_lines or []):
        t = _line_t(x)
        txt = _line_text(x)
        if t < 0 or not txt:
            continue
        if dur and t > dur - 0.05:
            continue
        cand.append((round(float(t), 2), txt))
    cand.sort(key=lambda r: r[0])
    for t, txt in cand:
        i = bisect.bisect_left(times, t)
        conflict = False
        if i > 0 and abs(t - times[i - 1]) < min_line_gap:
            conflict = True
        if i < len(times) and abs(times[i] - t) < min_line_gap:
            conflict = True
        if conflict:
            continue
        times.insert(i, t)
        merged.insert(i, [t, txt])
        added.append([t, txt])
    return merged, added


def compute_delta(prev_lines, new_lines):
    """计算前端无感增量操作（纯函数）。

    因为上游采用 append-only（已发布行不变），正常情况下 common prefix 即全部旧行 →
    op='append'（只追加，不闪跳）；跳转补洞/极少数尾部纠正时 op='replace_tail'，
    前端删除 t >= replace_tail_from 的行再把 tail 追加即可。
    """
    prev = [list(x) for x in (prev_lines or [])]
    new = [list(x) for x in (new_lines or [])]
    k = 0
    n = min(len(prev), len(new))
    while k < n and prev[k][0] == new[k][0] and prev[k][1] == new[k][1]:
        k += 1
    if k == len(prev):
        append = new[k:]
        return {
            'op': 'append' if append else 'noop',
            'append': append,
            'replace_tail_from': None,
            'tail': [],
            'prefix_kept': k,
            'lines_count': len(new),
        }
    if k == len(new):
        return {
            'op': 'replace_tail',
            'append': [],
            'replace_tail_from': round(float(prev[k][0]), 2),
            'tail': [],
            'prefix_kept': k,
            'lines_count': len(new),
        }
    start_t = min(float(prev[k][0]), float(new[k][0]))
    return {
        'op': 'replace_tail',
        'append': [],
        'replace_tail_from': round(start_t, 2),
        'tail': new[k:],
        'prefix_kept': k,
        'lines_count': len(new),
    }


# ============================================================================
# 五、依赖注入契约与调度器
# ============================================================================
def _normalize_deps(deps):
    """把外部依赖规整为统一 dict（缺省键为 None，不抛异常）。

    识别键（全部可选，离线测试全部 mock）：
      clock() -> float                       当前时间（秒）；测试可用模拟时钟
      capability() -> dict                   硬件能力：{'device':'cuda'|'igpu'|'cpu','asr_available':bool,'asr_rtf':float,'tier_hint':...}
      discover(item) -> dict                 {'mode':'timed'|'ordered'|'none','timed':[[t,name]],'names':[..],'source_label':..}
      asr_read_cached(item) -> dict          已有 ASR 缓存 {'lines','chars','covered_to','lang'}（零开销）
      asr_transcribe(item, start, end, tier) -> dict  {'ok','lines':[[t,text(,end)]],'chars','lang'}
      energy_boundaries(item, start, end) -> list  静音区间 [[a,b],...]（可选）
      identify(item, seg_meta, asr_lines, tier, hint, candidates) -> {'ok','name','score','lines'|None,'source'}
      lyric_for(item, name, dur_hint) -> lines|None  按歌名拿原词 LRC（可走缓存/曲库）
      align(item, seg_meta, cand_lines, asr_lines, tier, partial, opts) -> fit dict  （可选，自定义对齐器）
      llm_assist(item, seg_meta, asr_lines, opts) -> dict  分段级 LLM 找词桥接结果（可选，W43；返回 None 表示回退原逻辑）
      meta_songid(item, asr_lines, opts) -> dict  W53 简介/评论歌名→LLM+ASR 歌单顺序/时间轴结果（可选；缺省跳过）
      archive_get(item) -> dict|None         已固化歌词/档案读取
      archive_put(item, result) -> None      完成时固化
      store_load(key) -> state|None          断点续跑检查点读取
      store_save(key, state) -> None         断点续跑检查点写入
      emit(event) -> None                    事件/进度回调
    """
    d = dict(deps or {})
    out = {}
    for k in ('asr_read_cached', 'asr_transcribe', 'energy_boundaries', 'identify', 'lyric_for', 'excerpt_pool', 'whole_candidate', 'align',
              'discover', 'archive_get', 'archive_put', 'store_load', 'store_save', 'emit', 'llm_assist', 'meta_songid', 'platform_subtitle'):
        v = d.get(k)
        out[k] = v if callable(v) else None
    out['clock'] = d.get('clock') if callable(d.get('clock')) else None
    cap = d.get('capability')
    out['capability'] = cap if callable(cap) else (lambda caps=cap: caps if isinstance(caps, dict) else {})
    return out


def _tier_index(t):
    try:
        return TIER_ORDER.index(t)
    except Exception:
        return len(TIER_ORDER) - 1


def _lower_tier(t):
    i = _tier_index(t)
    if i <= 0:
        return None
    return TIER_ORDER[i - 1]


class LongMixScheduler:
    """长混剪动态拼接歌词调度器（纯逻辑，可在单线程或 runner 线程中 tick 驱动）。"""

    def __init__(self, item, deps=None, config=None, key=None, force=False, defer_init=False):
        self._lock = threading.RLock()
        self.item = dict(item or {})
        self.key = str(key or _item_key(self.item))
        self.dur = _duration_of(self.item)
        self.cfg = dict(DEFAULT_CONFIG)
        if isinstance(config, dict):
            self.cfg.update(config)
        if isinstance(self.item.get('long_mix_config'), dict):
            self.cfg.update(self.item.get('long_mix_config'))
        self.deps = _normalize_deps(deps)
        self.clock = self.deps.get('clock') or time.time
        self.force = bool(force or self.cfg.get('force'))
        self.rate = max(0.25, min(8.0, _fnum(self.item.get('playback_rate', self.cfg.get('playback_rate', 1.0)), 1.0)))
        # W87：串烧分流——完整歌曲串烧走既有 long_mix 拼接；剪辑歌曲串烧走既有 mashup 多歌混剪工作流
        _wf = str(self.cfg.get('medley_workflow') or self.item.get('medley_type') or 'full').strip().lower()
        self.medley_workflow = 'clip' if _wf in ('clip', 'clip_medley', 'edited', 'mix', 'remix') else 'full'
        self._clip_done = False
        self._clip_result = None

        # 运行状态
        self.started_at = self._now()
        self._last_now = None
        self.playhead = max(0.0, min(self.dur, _fnum(self.cfg.get('start_playhead'), 0.0)))
        self.version = 0
        self.lines = []
        self._times = []
        self._published_lines = []
        self._published_stable = 0.0
        self.stable_until = 0.0
        self.segments = []
        self._sid_seq = 1
        self.asr_ranges = []        # 已成功识别区间 [(a,b)]（合并后）
        self.asr_dead_ranges = []   # 失败/放弃区间（不再重试，但阻塞完整覆盖）
        self.asr_lines = []         # 全局时间 ASR 行
        self.asr_chars = []
        self.asr_lang = ''
        self.names = []
        self.name_cursor = 0
        self.playlist_mode = 'none'
        self.playlist_source = ''
        self.timed_fixed = False
        self.no_auto_segments = False
        self.survival_inited = False
        self.emergency = bool(self.cfg.get('emergency'))
        self.tier = 'full'
        self.tier_history = []
        self.degraded_reasons = []
        self.done = False
        self.done_at = None
        self._finished = False   # 完成收尾（固化档案/写缓存）已结束（W12：避免 done 早于缓存写入被二次进入误判）
        self.cached = False
        self.resumed = False
        self.error = ''
        self.timeline_suspect = False
        self._abort_cb = None
        self.asr_consecutive_fail = 0
        self.asr_fail_total = 0
        self._archived = False
        self._llm_assist_used = set()   # W43：已介入分段 sid 集合（每首最多 max_segments 段）
        self._llm_assist_calls = 0      # W43：桥接调用次数（含失败/被护栏拒绝）
        self._llm_assist_ok = 0         # W43：护栏通过并采用次数
        self._llm_assist_wall = 0.0     # W43：累计墙钟耗时（秒，用于 budget_sec）
        self._llm_last = {}             # W44.3：最近一次 LLM 辅助尝试的诊断信息（原因/provider/model/错误码）
        self._meta_songid_res = None    # W53：简介/评论区歌名→LLM+ASR 工作流原始结果（None=未运行）
        self._meta_songlist = []        # W53：LLM 分析并护栏后的歌单（含时间/来源/置信度）
        self._llm_order = []            # W53：LLM 确定的歌名顺序
        self._meta_songid_diag = {}     # W53：工作流诊断（是否采用/回退原因）
        self._last_checkpoint_at = self.started_at
        self._ticks = 0
        self.est_rtf = 0.35
        self.est_seg_overhead = 0.5
        self._cached_result = None
        self.stats = {
            'first_lyric_wall': None, 'first_lyric_delay_sec': None, 'first_lyric_playhead': None,
            'first_lyric_ahead_sec': None, 'done_wall': None, 'playback_end_wall': round(self.dur / self.rate, 3) if self.dur else None,
            'completed_before_end': None, 'playhead_at_done': None, 'video_media_per_wall': None,
            'speed_vs_playback': None, 'asr_calls': 0, 'asr_fail': 0, 'asr_wall_sec': 0.0,
            'transcribe_media_sec': 0.0, 'last_asr_rtf': None, 'identify_calls': 0, 'identify_wall_sec': 0.0,
            'lyric_for_calls': 0, 'lyric_for_wall_sec': 0.0, 'versions': 0, 'tier_changes': 0,
            'checkpoints': 0, 'segments_done': 0, 'segments_skipped': 0, 'segments_failed': 0,
            'low_confidence_segments': 0, 'asr_only_segments': 0, 'archive_hit': False,
            'archive_puts': 0, 'reused_from': '', 'ticks': 0,
        }

        # V2：歌单解析/整条曲库检索/LLM 定序/档案复用/ASR 缓存装载全部延后到后台线程首个 _step，
        # __init__ 只初始化纯内存字段，保证 start_long_mix 立即返回、_REG_LOCK 不被联网检索占用。
        self._whole_lib_pending = False
        self._inited = False
        self.tier = self._pick_initial_tier()
        if self.tier == 'survival':
            self.no_auto_segments = True
        if not defer_init:
            # 兼容直接构造调度器的离线/测试调用方：默认同步完成初始化；
            # 只有 LongMixRunner（HTTP start 路径）传 defer_init=True 走后台懒初始化。
            self._ensure_inited()

    # ---------- 基础 ----------
    def _now(self):
        try:
            return float(self.clock())
        except Exception:
            return time.time()

    def _emit(self, ev):
        fn = self.deps.get('emit')
        if not fn:
            return
        try:
            ev = dict(ev or {})
            ev.setdefault('key', self.key)
            ev.setdefault('ts', round(self._now(), 3))
            fn(ev)
        except Exception:
            pass

    def _sync_clock(self):
        """根据真实/模拟时钟推进播放头（依赖调用耗时也会计入，模拟真实播放不等人）。"""
        now_v = self._now()
        if self._last_now is None:
            self._last_now = now_v
            return now_v
        dt = now_v - self._last_now
        if dt > 0:
            self._last_now = now_v
            if self.dur > 0:
                self.playhead = min(self.dur, self.playhead + dt * self.rate)
        return now_v

    def seek(self, playhead, now=None):
        """跳转到指定播放位置：优先识别/拼接落点区间，并回填补洞。"""
        with self._lock:
            t = max(0.0, min(self.dur, _fnum(playhead, 0.0)))
            jumped = abs(t - self.playhead) > 2.0
            self.playhead = t
            self._last_now = float(now) if now is not None else self._now()
            if jumped and not self.done:
                self._emit({'type': 'long_mix_seek', 'playhead': round(t, 2)})

    # ---------- 初始化：歌单 / 模式 / 复用 ----------
    def _ensure_inited(self):
        """后台 tick 内执行一次的重型初始化（复用现有 runner 线程，不新增线程/定时器）。"""
        if self._inited:
            return
        self._inited = True
        # V2：缓存/档案复用优先于任何联网歌单/整条曲库检索；命中即直接完成
        self._try_reuse()
        if self.done:
            return
        # 1) 解析歌单/时间戳 + W107 whole-first（现位于后台线程，不再阻塞 start/status）
        self._init_playlist()
        if getattr(self, '_whole_lib_pending', False):
            self.tier = 'full'
            self.degraded_reasons = []
            self._finish()
            self._emit({'type': 'long_mix_whole_lib', 'key': self.key,
                        'name': (self.stats.get('whole_library') or {}).get('name') or '',
                        'lines': len(self.lines), 'playlist_source': self.playlist_source})
            return
        # 4) 断点续跑（未命中完成缓存时）
        if not self.done and not self.force:
            self._try_resume()
        # 5) 已有 ASR 缓存复用（零 GPU）
        if not self.done:
            self._load_cached_asr()
        # 5.5) W53：简介/评论区歌名信息 → LLM 分析 + ASR 多证据
        if not self.done:
            self._meta_songid_stage()
        self._emit({
            'type': 'long_mix_start', 'key': self.key, 'duration': round(self.dur, 2),
            'tier': self.tier, 'playlist_mode': self.playlist_mode, 'names': list(self.names),
            'cached': self.cached, 'resumed': self.resumed,
        })

    def _init_playlist(self):
        item = self.item
        mode = 'none'
        names = []
        timed = []
        src_label = ''
        if self.deps.get('discover'):
            try:
                d = self.deps['discover'](item)
            except Exception:
                d = None
            if isinstance(d, dict):
                mode = str(d.get('mode') or 'none')
                names = [str(x).strip() for x in (d.get('names') or []) if str(x).strip()]
                for x in (d.get('timed') or []):
                    try:
                        if isinstance(x, dict):
                            timed.append([_fnum(x.get('start', x.get('t')), 0.0), str(x.get('name') or '').strip()])
                        else:
                            timed.append([_fnum(x[0], 0.0), str(x[1] if len(x) > 1 else '').strip()])
                    except Exception:
                        continue
                src_label = str(d.get('source_label') or '')
        if mode == 'none':
            raw_timed = item.get('long_mix_timed') or item.get('tracklist_timed')
            if isinstance(raw_timed, list) and len(raw_timed) >= 1:
                for x in raw_timed:
                    try:
                        timed.append([_fnum(x[0], 0.0), str(x[1] if len(x) > 1 else '').strip()])
                    except Exception:
                        continue
                if len(timed) >= 2:
                    mode = 'timed'
                    src_label = src_label or '显式时间轴目录'
            raw_names = item.get('long_mix_names') or item.get('tracklist')
            if mode == 'none' and isinstance(raw_names, list) and len(raw_names) >= 2:
                names = [str(x).strip() for x in raw_names if str(x).strip()]
                if len(names) >= 2:
                    mode = 'ordered'
                    src_label = src_label or '显式歌单顺序'
        if mode == 'none':
            tnames = parse_title_tracklist(item.get('title') or '')
            if len(tnames) >= 2:
                mode = 'ordered'
                names = tnames
                src_label = '标题歌单解析'
        # 清理（W106：样板句/无效歌名不得进入分段；过滤后歌单不足 2 首则不做 ordered 硬切）
        names = [n for n in names if n][:64]
        names = [n for n in names if not _is_junk_track_name(n)]
        timed = [[t, n] for t, n in timed if t >= 0][:64]
        timed = [[t, n] for t, n in timed if str(n or '').strip() and not _is_junk_track_name(n)]
        timed.sort(key=lambda r: r[0])
        if mode == 'ordered' and len(names) < 2:
            mode = 'none'
            names = []
            src_label = ((src_label or '') + '（样板/无效歌名已剔除）').strip()
        if mode == 'timed' and len(timed) < 2:
            mode = 'none'
            timed = []
            src_label = ((src_label or '') + '（样板/无效时间轴已剔除）').strip()
        self.playlist_source = src_label
        # W107 (_whole_first_w107)：整条先走曲库同名候选（带时间戳）——自动解析出的歌单/标题切段常误切
        # （如《古风DJ大串烧》降调 被「|」切成 2 段），曲库若存在同名且覆盖整条的词条则整条采用直接完成；
        # 未命中返回 False，原 timed/ordered/dynamic 逻辑零变化。显式时间轴（mode=timed）仍以时间轴为准。
        if mode in ('ordered', 'none') and self.dur >= 120.0 and self.deps.get('whole_candidate'):
            if self._try_whole_library():
                return
        if mode == 'timed' and len(timed) >= 2:
            self.playlist_mode = 'timed'
            self.names = []
            self.name_cursor = 0
            self.timed_fixed = True
            segs = build_timed_segments(timed, self.dur, self.cfg)
            self.segments = [self._new_segment(s['start'], s['end'], True, name_hint=s.get('name_hint') or '',
                                              timed=True, kind=s.get('kind') or 'song') for s in segs]
            for s, src in zip(self.segments, segs):
                if src.get('kind') == 'intro':
                    s['status'] = 'skipped'
                    s['finalized'] = True
            self._reindex_segments()
        elif mode == 'ordered' and len(names) >= 1:
            # W93-C：无时间轴歌单 → playlist_llm_router 用「简介/评论歌单 + ASR 分块证据」
            # LLM 定序 + 多重证据融合，估计每首起始时间（ASR 段边界），升级为 timed 固定分段。
            # 失败/低置信/无 ASR 时保持旧 ordered 行为（name_cursor 顺序分配），零回归。
            ref = None
            if self.cfg.get('ordered_llm_refine') is not False:
                try:
                    import playlist_llm_router as _plr
                    import inspect as _ins
                    # W110（P1-2）：限制定序 LLM 单次等待预算，避免慢本地模型长时间串行阻塞歌单初始化
                    # 兼容旧 mock / 第三方 refine(it) 单参签名：不支持 cfg 时保持原调用方式
                    try:
                        _has_cfg = 'cfg' in _ins.signature(_plr.refine).parameters
                    except Exception:
                        _has_cfg = True
                    if _has_cfg:
                        ref = _plr.refine(item, cfg={'llm_timeout_sec': float(self.cfg.get('ordered_llm_timeout_sec') or 12.0)})
                    else:
                        ref = _plr.refine(item)
                except Exception:
                    ref = None  # W93C refine 失败只回退旧行为，不影响收尾
            if ref and ref.get('ok') and len(ref.get('timed') or []) >= 2:
                self.playlist_mode = 'timed'
                self.playlist_source = ((src_label + ' + ') if src_label else '') + 'W93C ASR定序'
                self.timed_fixed = True
                self.names = []
                self.name_cursor = 0
                segs = build_timed_segments(ref['timed'], self.dur, self.cfg)
                self.segments = [self._new_segment(s['start'], s['end'], True, name_hint=s.get('name_hint') or '',
                                                   timed=True, kind=s.get('kind') or 'song') for s in segs]
                for s, src2 in zip(self.segments, segs):
                    if src2.get('kind') == 'intro':
                        s['status'] = 'skipped'
                        s['finalized'] = True
                self._reindex_segments()
                try:
                    self.stats['w93c_refine'] = ref.get('report') or {}
                except Exception:
                    pass
                self._emit({'type': 'long_mix_playlist_refined_w93c', 'key': self.key,
                            'n_timed': len(ref.get('timed') or []),
                            'llm_used': bool((ref.get('report') or {}).get('llm_used')),
                            'conf': (ref.get('report') or {}).get('conf')})
            else:
                self.playlist_mode = 'ordered'
                self.names = names
                self.name_cursor = 0
        else:
            self.playlist_mode = 'dynamic'
            self.names = []
            self.name_cursor = 0
            # W106 的整条曲库同名候选已提前到统一入口（_whole_first_w107），此处不再重复检索

    def _try_whole_library(self):
        """W106：整条曲库同名候选（如串烧自身词条）自带整条时间戳时，直接整条采用。
        条件严格：同名强相关（由 whole_candidate 保证）+ >=6 行 + 末行时间落在 [0.45,1.40]×时长；
        0.80~1.25 内线性对齐到整条视频时长。不命中返回 False，后续流程零变化。"""
        fn = self.deps.get('whole_candidate')
        if not fn or not self.dur or self.dur < 120.0:
            return False
        try:
            cand = fn(self.item)
        except Exception:
            return False
        if not isinstance(cand, dict):
            return False
        lines = _clean_candidate_lines(cand.get('lines') or [])
        if len(lines) < 6:
            return False
        ts = [float(t) for t, _ in lines if float(t) >= 0]
        if len(ts) < 6:
            return False
        last = max(ts)
        if last <= 0:
            return False
        ratio = last / float(self.dur)
        # V2：只在时间戳比例与线性缩放区间一致时采用，杜绝 0.70/1.35 边界原比例硬贴导致尾段无词
        if ratio < 0.80 or ratio > 1.25:
            self.stats['whole_reject_reason'] = 'ratio_out_of_scale_range:%.3f' % ratio
            return False
        # V2：防改词/错版误套闸——本地已有缓存 ASR（>=15 行）且与候选原词匹配率 <15% 时拒绝套用
        if self._whole_conflicts_cached_asr(lines):
            self.stats['whole_reject_reason'] = 'conflict_cached_asr'
            return False
        scale = self.dur / last
        out = []
        for t, txt in lines:
            tt = float(t) * scale
            tt = round(max(0.0, min(self.dur - 0.05, tt)), 2)
            out.append([tt, str(txt)])
        out.sort(key=lambda r: r[0])
        if len(out) < 6:
            return False
        # V2：候选去重多样性闸——非整曲重复刷屏式候选（uniq<45%）不整条套用，防误把某单曲/副歌循环贴满多曲串烧
        _ns = [norm_text(x[1]) for x in out if len(norm_text(x[1])) >= 3]
        if len(_ns) >= 20 and (len(set(_ns)) / len(_ns)) < 0.45:
            self.stats['whole_reject_reason'] = 'low_diversity'
            return False
        name = str(cand.get('name') or cand.get('title') or '').strip()
        seg = self._new_segment(0.0, self.dur, True, name_hint=name, timed=True, kind='song')
        seg['status'] = 'done'
        seg['finalized'] = True
        seg['lyric_name'] = name
        seg['source'] = 'whole_lib:' + str(cand.get('pid') or '')
        seg['score'] = round(_fnum(cand.get('score'), 0.9), 3)
        seg['cand_lines'] = [[float(t), str(txt)] for t, txt in lines]
        seg['whole_lib'] = True
        seg['lines'] = out[:600]
        seg['lines_count'] = len(seg['lines'])
        seg['info'] = {'matched': len(out), 'out_count': len(out), 'source': 'whole_lib',
                       'pid': str(cand.get('pid') or ''), 'scale': round(scale, 4),
                       'cand_last': round(last, 2), 'dur': round(self.dur, 2)}
        self.segments = [seg]
        self._reindex_segments()
        self.lines = [list(x) for x in out[:600]]
        self._times = [x[0] for x in self.lines]
        self._published_lines = [list(x) for x in self.lines]
        self.version = 1
        self.stable_until = self.dur
        self._published_stable = self.dur
        self.timed_fixed = True
        self.no_auto_segments = True
        self.playlist_mode = 'whole_lib'
        self.playlist_source = ((self.playlist_source or '整条曲库同名候选') + ' + 整条曲库同名候选(带时间戳)').strip(' +')
        self.stats['whole_library'] = {'name': name, 'pid': str(cand.get('pid') or ''), 'lines': len(self.lines),
                                       'scale': round(scale, 4), 'cand_last': round(last, 2), 'ratio': round(ratio, 3)}
        self._whole_lib_pending = True
        return True

    def _whole_conflicts_cached_asr(self, cand_lines):
        """只读本地 ASR 缓存做低成本文本核验：有充分 ASR 证据却几乎对不上候选原词则判疑似改词/错版。"""
        try:
            fn = self.deps.get('asr_read_cached')
            if not fn:
                return False
            d = fn(self.item)
        except Exception:
            return False
        if not isinstance(d, dict):
            return False
        raw = d.get('lines') or []
        asr_txt = []
        for x in raw:
            t = _line_text(x) if not isinstance(x, (list, tuple)) else str(x[1] if len(x) > 1 else '')
            t = norm_text(t)
            if len(t) >= 5:
                asr_txt.append(t)
        if len(asr_txt) < 15:
            return False
        cand_norm = [norm_text(_line_text(x) if not isinstance(x, (list, tuple)) else str(x[1] if len(x) > 1 else ''))
                     for x in cand_lines]
        cand_norm = [c for c in cand_norm if len(c) >= 4]
        if not cand_norm:
            return True
        step = max(1, len(asr_txt) // 30)
        sample = asr_txt[::step][:30]
        hit = 0
        for a in sample:
            for c in cand_norm:
                if a in c or c in a or _text_sim_loose(a, c) >= 0.55:
                    hit += 1
                    break
        return (hit / len(sample)) < 0.15

    def _pick_initial_tier(self):
        forced = self.cfg.get('tier')
        if forced in TIERS:
            return forced
        try:
            cap = self.deps['capability']() or {}
        except Exception:
            cap = {}
        if not isinstance(cap, dict):
            cap = {}
        hint = cap.get('tier_hint')
        if hint in TIERS:
            return hint
        device = str(cap.get('device') or ('cuda' if cap.get('cuda') else 'cpu')).lower()
        asr_ok = cap.get('asr_available', True)
        rtf = _fnum(cap.get('asr_rtf'), 0.0)
        if rtf > 0:
            self.est_rtf = max(0.02, min(5.0, rtf))
        if not asr_ok:
            return 'survival'
        if device == 'cuda':
            if rtf <= 0 or rtf <= 0.55:
                return 'full'
            if rtf <= 0.95:
                return 'fast'
            return 'survival'
        if device == 'igpu':
            return 'fast' if (rtf <= 0 or rtf <= 0.95) else 'survival'
        # cpu
        if rtf > 0 and rtf < 0.55 and cap.get('cpu_ok_for_asr'):
            return 'fast'
        return 'survival'

    def _try_reuse(self):
        if self.done:
            return
        if self.force or not self.deps.get('archive_get'):
            return
        try:
            cached = self.deps['archive_get'](self.item)
        except Exception:
            cached = None
        if not isinstance(cached, dict):
            return
        if self._adopt_cached(cached):
            self.cached = True
            self.stats['archive_hit'] = True
            self._archived = True
            self._emit({'type': 'long_mix_archive_hit', 'reused_from': self.stats.get('reused_from'),
                        'lines_count': len(self.lines)})

    def _adopt_cached(self, cached):
        lines = cached.get('lines')
        if not cached.get('ok') or not isinstance(lines, list) or len(lines) < 1:
            return False
        if cached.get('has_time') is False:
            return False
        clean = []
        for x in lines:
            t = _line_t(x)
            txt = _line_text(x)
            if t < 0 or not txt:
                continue
            if self.dur and t > self.dur + 0.5:
                continue
            clean.append([round(float(t), 2), txt])
        clean.sort(key=lambda r: r[0])
        if not clean:
            return False
        # 1) 本模块上次完成的长混剪结果
        lm_done = bool(cached.get('long_mix') and (
            cached.get('long_mix_done') or cached.get('long_mix_state') in ('done', 'degraded', 'done_degraded', 'degraded_done')))
        if cached.get('long_mix') and not lm_done:
            return False  # 长混剪中间结果不当作完成缓存
        if lm_done:
            # 旧版 survival 由比例硬铺/外推铺满生成，带有多余未唱句；仅复用当前 sung_excerpt 版本产出的结果
            if str(cached.get('long_mix_tier') or '') == 'survival' and cached.get('long_mix_alg') != MODULE_VERSION:
                return False
            # 修复：旧版 survival 误判产生的「3 行降级完成缓存」不能再被当作已完成复用（长视频且行数极少）
            if (str(cached.get('long_mix_tier') or '') == 'survival' and len(clean) < 5
                    and self.dur >= 900.0 and bool(cached.get('long_mix'))):
                return False
            self.lines = clean
            self._times = [x[0] for x in clean]
            self._published_lines = [list(x) for x in clean]
            self.version = int(cached.get('long_mix_version') or cached.get('version') or 1)
            self.stable_until = _fnum(cached.get('stable_until'), self.dur)
            self._published_stable = self.stable_until
            self.tier = cached.get('long_mix_tier') if cached.get('long_mix_tier') in TIERS else self.tier
            self.timeline_suspect = bool(cached.get('timeline_suspect'))
            self.degraded_reasons = list(cached.get('degraded_reasons') or [])
            pub = cached.get('segments')
            self.segments = []
            if isinstance(pub, list) and pub:
                for i, s in enumerate(pub):
                    if not isinstance(s, dict):
                        continue
                    seg = self._new_segment(_fnum(s.get('start'), 0.0), _fnum(s.get('end'), self.dur), True,
                                            name_hint=str(s.get('name_hint') or s.get('name') or ''),
                                            timed=bool(s.get('timed')))
                    seg['lyric_name'] = str(s.get('name') or seg['name_hint'] or '')
                    seg['status'] = 'done' if int(s.get('lines_count') or 0) > 0 else 'skipped'
                    seg['finalized'] = True
                    seg['lines_count'] = int(s.get('lines_count') or 0)
                    seg['low_confidence'] = bool(s.get('low_confidence'))
                    seg['end'] = _fnum(s.get('end'), self.dur)
                    self.segments.append(seg)
            else:
                seg = self._new_segment(0.0, self.dur, True, name_hint=str(cached.get('match') or ''))
                seg['status'] = 'done'
                seg['finalized'] = True
                seg['lines_count'] = len(clean)
                self.segments.append(seg)
            self._reindex_segments()
            self.done = True
            self.done_at = self._now()
            if isinstance(cached.get('stats'), dict):
                for k, v in cached['stats'].items():
                    self.stats[k] = v
            self.stats['reused_from'] = 'long_mix_archive'
            self.stats['archive_hit'] = True
            self.stats['lines_count'] = len(clean)
            self._cached_result = self.get_result(final=True)
            self._cached_result['cached'] = True
            self._cached_result['reused_from'] = 'long_mix_archive'
            return True
        # 2) 已有完整可信的单曲/合集缓存（同视频已算过不重复）
        src = str(cached.get('source') or '')
        if src == 'long_mix':
            return False
        last_t = max(x[0] for x in clean)
        dur_ok = (self.dur <= 0) or (last_t >= self.dur * float(self.cfg['reuse_min_ratio']))
        trusted = bool(cached.get('smart_verified') or cached.get('verified_audio') or
                       cached.get('manual_aligned') or src in ('compilation', 'bilibili', 'bitran', 'bili_cc'))
        if not (dur_ok and trusted and len(clean) >= 4):
            return False
        self.lines = clean
        self._times = [x[0] for x in clean]
        self._published_lines = [list(x) for x in clean]
        self.version = 1
        self.stable_until = round(min(self.dur, last_t + 1.0), 2) if self.dur else last_t
        if self.dur and last_t >= self.dur * 0.92:
            self.stable_until = self.dur
        self._published_stable = self.stable_until
        self.segments = []
        seg = self._new_segment(0.0, self.dur or last_t, True, name_hint=str(cached.get('match') or ''))
        seg['lyric_name'] = str(cached.get('match') or '')
        seg['status'] = 'done'
        seg['finalized'] = True
        seg['lines_count'] = len(clean)
        seg['source'] = src
        self.segments.append(seg)
        self._reindex_segments()
        self.done = True
        self.done_at = self._now()
        self.timeline_suspect = bool(cached.get('timeline_suspect'))
        self.stats['reused_from'] = src or 'legacy_cache'
        self.stats['archive_hit'] = True
        self.stats['lines_count'] = len(clean)
        self._cached_result = self.get_result(final=True)
        self._cached_result['cached'] = True
        self._cached_result['reused_from'] = self.stats['reused_from']
        return True

    def _is_aborted(self):
        cb = self._abort_cb
        if callable(cb):
            try:
                return bool(cb())
            except Exception:
                return False
        return False

    def _fresh_timed_signature(self):
        return [(round(_fnum(s.get('start'), 0.0), 1), str(s.get('name_hint') or '').strip())
                for s in self.segments if s.get('kind', 'song') == 'song']

    def _try_resume(self):
        if self.done or not self.deps.get('store_load'):
            return
        try:
            st = self.deps['store_load'](self.key)
        except Exception:
            st = None
        if isinstance(st, dict) and self.import_state(st):
            self.resumed = True
            self._emit({'type': 'long_mix_resume', 'version': self.version, 'lines_count': len(self.lines),
                        'segments': len(self.segments)})

    def _load_cached_asr(self):
        if self.done or not self.deps.get('asr_read_cached'):
            return
        try:
            d = self.deps['asr_read_cached'](self.item)
        except Exception:
            d = None
        if not isinstance(d, dict):
            return
        lines = d.get('lines') or []
        cov = _fnum(d.get('covered_to'), 0.0)
        if not lines:
            return
        cov = min(self.dur if self.dur > 0 else cov, cov if cov > 0 else self.dur)
        if cov <= 0:
            return
        self._ingest_asr_lines(lines, 0.0, cov)
        if isinstance(d.get('chars'), list):
            self.asr_chars.extend(list(d['chars']))
        if d.get('lang'):
            self.asr_lang = str(d.get('lang'))
        self._asr_platform = (str(d.get('source') or '') == 'bili_ai_sub_asr')
        self._add_range(0.0, cov)
        if not self.done:
            self._refresh_segments()
        self.stats['asr_cache_reused_to'] = round(cov, 2)

    # ---------- 分段对象与索引 ----------
    def _new_segment(self, start, end, sealed, name_hint='', timed=False, kind='song'):
        seg = {
            'sid': 's%d' % self._sid_seq, 'idx': 0, 'start': round(max(0.0, _fnum(start, 0.0)), 2),
            'end': round(min(self.dur, _fnum(end, self.dur)), 2) if end is not None else None,
            'sealed': bool(sealed), 'name_hint': str(name_hint or ''), 'kind': kind or 'song',
            'status': 'pending', 'lines': [], 'lyric_name': '', 'score': 0.0, 'source': '',
            'cand_lines': None, 'identified': None, 'updates': 0, 'attempts': 0, 'id_attempts': 0,
            'errors': [], 'finalized': False, 'proc_cov': -1.0, 'low_confidence': False,
            'asr_only': False, 'timed': bool(timed), 'info': {}, 'lines_count': 0,
            'split_done': False, 'split_last_count': 0, 'probed': False, 'planned': False, 'error': '',
        }
        self._sid_seq += 1
        return seg

    def _reindex_segments(self):
        self.segments.sort(key=lambda s: (float(s.get('start') or 0.0), float(s.get('end') or 0.0)))
        for i, s in enumerate(self.segments):
            s['idx'] = i

    def _seg_public(self, s):
        end_v = s.get('end')
        return {
            'sid': s.get('sid'), 'idx': int(s.get('idx') or 0),
            'start': round(_fnum(s.get('start'), 0.0), 2),
            'end': round(_fnum(end_v, self.dur), 2) if end_v is not None else None,
            'sealed': bool(s.get('sealed')), 'kind': s.get('kind') or 'song',
            'status': s.get('status') or 'pending',
            'name': s.get('lyric_name') or s.get('name_hint') or '',
            'name_hint': s.get('name_hint') or '',
            'score': round(_fnum(s.get('score'), 0.0), 3),
            'source': s.get('source') or '',
            'lines_count': int(s.get('lines_count') or 0),
            'low_confidence': bool(s.get('low_confidence')),
            'asr_only': bool(s.get('asr_only')),
            'timed': bool(s.get('timed')),
            'planned': bool(s.get('planned')),
            'updates': int(s.get('updates') or 0),
            'error': str(s.get('error') or ''),
            'origin_source': str(s.get('origin_source') or ''),
            'llm_assisted': bool(s.get('origin_source') == 'llm_assist' or s.get('llm_assist')),
            'llm_trigger': str((s.get('llm_assist') or {}).get('trigger') or '') if isinstance(s.get('llm_assist'), dict) else '',
            'llm_model': str((s.get('llm_assist') or {}).get('model') or '') if isinstance(s.get('llm_assist'), dict) else '',
        }

    # ---------- ASR 区间 / 缓存 ----------
    def _merge_ranges(self, ranges, tol=0.5):
        rows = sorted((round(float(a), 2), round(float(b), 2)) for a, b in (ranges or []) if float(b) > float(a))
        out = []
        for a, b in rows:
            if out and a <= out[-1][1] + tol:
                out[-1] = (out[-1][0], max(out[-1][1], b))
            else:
                out.append((a, b))
        return out

    def _add_range(self, a, b):
        a = max(0.0, _fnum(a, 0.0))
        b = min(self.dur if self.dur > 0 else _fnum(b, 0.0), _fnum(b, 0.0))
        if b <= a:
            return
        self.asr_ranges = self._merge_ranges(list(self.asr_ranges) + [(a, b)])

    def _add_dead_range(self, a, b):
        a = max(0.0, _fnum(a, 0.0))
        b = min(self.dur if self.dur > 0 else _fnum(b, 0.0), _fnum(b, 0.0))
        if b <= a:
            return
        self.asr_dead_ranges = self._merge_ranges(list(self.asr_dead_ranges) + [(a, b)])

    def _all_ranges(self):
        return self._merge_ranges(list(self.asr_ranges) + list(self.asr_dead_ranges))

    def _covered_total(self):
        return sum(b - a for a, b in self.asr_ranges)

    def _dead_total(self):
        return sum(b - a for a, b in self.asr_dead_ranges)

    def _frontier_ranges(self, t0=0.0):
        """从 t0 连续覆盖到的位置（只看真实识别区间）。"""
        cur = float(t0)
        for a, b in self.asr_ranges:
            if b <= cur + 0.05:
                continue
            if a > cur + 0.85:
                break
            cur = max(cur, b)
        return round(min(self.dur, cur), 2) if self.dur else round(cur, 2)

    def _is_covered_any(self, t):
        for a, b in self._all_ranges():
            if a - 0.85 <= t <= b + 0.85:
                return True
        return False

    def _first_uncovered(self, t0=0.0):
        if self.dur <= 0:
            return None
        cur = max(0.0, float(t0))
        for a, b in self._all_ranges():
            if b <= cur + 0.05:
                continue
            if a > cur + 0.85:
                return cur if cur < self.dur - 0.5 else None
            cur = max(cur, b)
        if cur >= self.dur - 0.5:
            return None
        return cur

    def _coverage_full(self):
        if self.dur <= 1.0:
            return True
        cur = 0.0
        for a, b in self.asr_ranges:
            if b <= cur + 0.05:
                continue
            if a > cur + 0.9:
                return False
            cur = max(cur, b)
            if cur >= self.dur - 0.65:
                return True
        return cur >= self.dur - 0.65

    def _coverage_end(self, start, end_limit=None):
        """从 start 起连续已识别到的位置（受 end_limit 限制；开放片段传 None 表示直到 dur）。"""
        limit = float(self.dur) if end_limit is None else min(float(self.dur), float(end_limit))
        t = float(start)
        if limit <= t:
            return t
        for a, b in self.asr_ranges:
            if b <= t + 0.5:
                continue
            if a > t + 0.85:
                break
            t = max(t, min(b, limit))
            if t >= limit - 1e-6:
                return limit
        return min(t, limit)

    def _chunk_len(self, first=False):
        if self.tier == 'fast':
            base = float(self.cfg['fast_chunk_sec'])
            return min(base, float(self.cfg['first_chunk_sec'])) if first else base
        base = float(self.cfg['asr_chunk_sec'])
        return min(base, float(self.cfg['first_chunk_sec'])) if first else base

    def _next_asr_range(self):
        if self.dur <= 0:
            return None
        total = self._covered_total() + self._dead_total()
        if total >= self.dur - 0.5:
            return None
        if self.playhead > 0.5 and not self._is_covered_any(self.playhead):
            start = max(0.0, self.playhead - 0.2)
        else:
            start = self._first_uncovered(0.0)
        if start is None:
            return None
        start = max(0.0, start)
        if start >= self.dur - 0.5:
            return None
        first = self._covered_total() <= 0.01
        end = min(self.dur, start + self._chunk_len(first=first))
        # 不重复覆盖已识别/已放弃区间的起点
        for a, b in sorted(self._all_ranges()):
            if a > start + 2.0 and a < end:
                end = a
                break
        if end <= start + 1.0:
            return None
        return round(start, 2), round(end, 2)

    def _ingest_asr_lines(self, lines, start, end, chars=None):
        existing = {(round(float(x[0]), 2), str(x[1])) for x in self.asr_lines}
        added = []
        for x in (lines or []):
            t = _line_t(x)
            txt = _line_text(x)
            if t < 0 or not txt:
                continue
            if t < float(start) - 1.0 or t > float(end) + 1.0:
                continue
            t = round(max(0.0, float(t)), 2)
            key = (t, txt)
            if key in existing:
                continue
            existing.add(key)
            row = [t, txt]
            ge = _line_given_end(x)
            if ge > t + 0.05:
                row.append(round(ge, 2))
            added.append(row)
        if added:
            self.asr_lines.extend(added)
            self.asr_lines.sort(key=lambda r: (r[0], r[1]))
        if isinstance(chars, list) and chars:
            self.asr_chars.extend(chars)

    def _transcribe(self, start, end, tier=None):
        """调用 ASR 适配器并计量耗时/实时率（RTF）。返回 (res, cost)。"""
        tier = tier or self.tier
        fn = self.deps.get('asr_transcribe')
        t0 = self._now()
        res = None
        if self._is_aborted():
            return {'ok': False, 'cancelled': True, 'error': '任务已取消', 'lines': []}, 0.0
        if not fn:
            res = {'ok': False, 'error': '未提供 ASR 适配器', 'lines': []}
        else:
            try:
                res = fn(self.item, float(start), float(end), tier)
            except Exception as e:
                if self._is_aborted():
                    return {'ok': False, 'cancelled': True, 'error': '任务已取消', 'lines': []}, 0.0
                res = {'ok': False, 'error': str(e)[:120], 'lines': []}
        if self._is_aborted():
            res = dict(res) if isinstance(res, dict) else {}
            res.update({'ok': False, 'cancelled': True, 'lines': res.get('lines') or []})
        t1 = self._now()
        self._sync_clock()
        cost = max(0.0, t1 - t0)
        media = max(0.0, float(end) - float(start))
        self.stats['asr_calls'] += 1
        self.stats['asr_wall_sec'] = round(self.stats['asr_wall_sec'] + cost, 3)
        if cost > 0 and media > 0:
            sample = cost / media
            if self.stats['asr_calls'] > 1:
                self.est_rtf = round(0.5 * self.est_rtf + 0.5 * sample, 4)
            else:
                self.est_rtf = round(sample, 4)
            self.est_rtf = max(0.01, min(8.0, self.est_rtf))
            self.stats['last_asr_rtf'] = round(sample, 3)
            self.stats['transcribe_media_sec'] = round(self.stats['transcribe_media_sec'] + media, 2)
        if not isinstance(res, dict):
            res = {'ok': False, 'error': 'ASR 返回格式异常', 'lines': []}
        res = dict(res)
        if not isinstance(res.get('lines'), list):
            res['lines'] = []
        res['ok'] = bool(res.get('ok') is not False)
        return res, cost

    def _run_asr_chunk(self, start, end):
        res, _cost = self._transcribe(start, end, self.tier)
        if res.get('cancelled') or self._is_aborted():
            return
        if not res.get('ok'):
            err = str(res.get('error') or 'asr_failed')[:100]
            self.asr_consecutive_fail += 1
            self.asr_fail_total += 1
            self.stats['asr_fail'] += 1
            self._add_dead_range(start, end)
            self._emit({'type': 'long_mix_asr_error', 'range': [start, end], 'error': err,
                        'fail_total': self.asr_fail_total})
            if self.tier != 'survival':
                self._set_tier('survival', 'asr_fail')
            else:
                self.emergency = True
                if 'survival_emergency' not in self.degraded_reasons:
                    self.degraded_reasons.append('survival_emergency')
            return
        self.asr_consecutive_fail = 0
        self._ingest_asr_lines(res.get('lines') or [], start, end, res.get('chars'))
        self._add_range(start, end)
        if res.get('lang'):
            self.asr_lang = str(res.get('lang'))
        self._refresh_segments()
        self._maybe_checkpoint()

    # ---------- 在线分段刷新 ----------
    def _refresh_segments(self):
        """根据当前 ASR 区间/行重新聚类未定时片段，并尽量复用已有片段对象（保留已发布行/状态）。"""
        if self.timed_fixed or self.no_auto_segments:
            return
        clusters = []
        for rs, re_ in self.asr_ranges:
            lines_in = [l for l in self.asr_lines if rs - 0.25 <= l[0] <= re_ + 0.25]
            if not lines_in:
                continue
            for c in cluster_asr_lines(lines_in, rs, re_, self.dur, self.cfg):
                c['range'] = (rs, re_)
                clusters.append(c)
        if not clusters:
            return
        old_segs = list(self.segments)
        used = set()
        new_list = []
        hint_limit = self._frontier_ranges(0.0)
        for c in clusters:
            c_span = max(0.5, float(c['end']) - float(c['start']))
            ov = []
            for s in old_segs:
                if id(s) in used:
                    continue
                s_end = _fnum(s.get('end'), self.dur)
                o = min(s_end, float(c['end'])) - max(float(s['start']), float(c['start']))
                if o > max(0.45, 0.34 * min(max(0.5, s_end - float(s['start'])), c_span)):
                    ov.append(s)
            if ov:
                ov.sort(key=lambda s: float(s['start']))
                if len(ov) == 1:
                    s = ov[0]
                    end_changed = abs(_fnum(s.get('end'), 0) - float(c['end'])) > 0.12 or (bool(s.get('sealed')) != bool(c['sealed']))
                    if not s.get('updates') and not s.get('identified') and not s.get('cand_lines'):
                        s['start'] = float(c['start'])
                    elif float(c['start']) < float(s['start']) - 0.8:
                        # 回填补洞使片段向前扩展：保留已发布行，但扩大窗口重算更早的行（前端用 replace_tail 插入）
                        s['start'] = round(float(c['start']), 2)
                        s['finalized'] = False
                        s['status'] = 'running' if s.get('updates') else 'pending'
                        s['proc_cov'] = min(_fnum(s.get('proc_cov'), 0.0), float(c['start']))
                    s['end'] = round(float(c['end']), 2)
                    s['sealed'] = bool(c['sealed'])
                    if end_changed:
                        if c['sealed'] and abs(_fnum(s.get('end'), 0) - float(c['end'])) > 0.12:
                            s['finalized'] = False
                            s['status'] = 'running' if s.get('updates') else 'pending'
                        if c['sealed']:
                            s['finalized'] = False
                            s['status'] = 'running' if s.get('updates') else 'pending'
                else:
                    last = ov[-1]
                    last['end'] = round(max(_fnum(last.get('end'), 0.0), float(c['end'])), 2)
                    last['sealed'] = bool(c['sealed'])
                    if c['sealed'] and not last.get('finalized'):
                        last['finalized'] = False
                        last['status'] = 'running' if last.get('updates') else 'pending'
                for s in ov:
                    used.add(id(s))
                new_list.extend(ov)
            else:
                seg = self._new_segment(c['start'], c['end'], c['sealed'])
                # 仅对从片头连续识别出的区间按顺序分配歌单名（跳转/补洞区域靠内容识曲）
                if self.names and self.name_cursor < len(self.names) and c['range'][0] <= hint_limit + 1.0:
                    seg['name_hint'] = self.names[self.name_cursor]
                    self.name_cursor += 1
                new_list.append(seg)
        # 保留未被任何簇匹配但已有产出/已收尾的旧片段（如连唱拆分出的片段）
        for s in old_segs:
            if id(s) not in used:
                if s.get('updates') or s.get('finalized') or s.get('status') in ('done', 'skipped', 'failed'):
                    new_list.append(s)
        # 去重（同一对象可能重复）
        uniq = []
        seen = set()
        for s in sorted(new_list, key=lambda z: (float(z.get('start') or 0.0), float(z.get('end') or 0.0))):
            if id(s) in seen:
                continue
            seen.add(id(s))
            uniq.append(s)
        self.segments = uniq
        self._reindex_segments()

    def _prefix_lines(self, lines, max_lines, max_span):
        out = []
        if not lines:
            return out
        t0 = lines[0][0]
        for l in lines:
            if len(out) >= max_lines:
                break
            if l[0] - t0 > max_span:
                break
            out.append(list(l))
        return out

    def _collect_asr_lines_in(self, lo, hi):
        return [list(x) for x in self.asr_lines if lo <= x[0] <= hi]

    def _lines_in_window(self, a, b):
        a = float(a)
        b = float(b)
        return [x for x in self.lines if a - 0.05 <= x[0] <= b + 0.05]

    def _display_ready_to(self):
        mx = 0.0
        if self.lines:
            mx = max(mx, float(self.lines[-1][0]))
        for s in self.segments:
            if s.get('kind') == 'intro':
                continue
            if s.get('finalized') or s.get('status') in ('done', 'skipped', 'failed'):
                mx = max(mx, _fnum(s.get('end'), 0.0))
        return round(min(self.dur, mx) if self.dur else mx, 2)

    def _compute_stable_until(self):
        """稳定边界：从 0 起连续「已封口且已收尾」的分段末尾；之前已发布的行永不变化。"""
        frontier = 0.0
        segs = sorted([s for s in self.segments if s.get('kind') != 'intro'],
                      key=lambda s: (float(s.get('start') or 0.0), float(s.get('end') or 0.0)))
        first = True
        for s in segs:
            if not s.get('sealed'):
                break
            if not (s.get('finalized') or s.get('status') in ('done', 'skipped', 'failed')):
                break
            st = float(s.get('start') or 0.0)
            en = _fnum(s.get('end'), self.dur)
            if first and frontier == 0.0:
                if st > float(self.cfg['leading_gap_allow']):
                    break
                first = False
                frontier = max(frontier, en)
                continue
            first = False
            if st > frontier + 1.6:
                break
            frontier = max(frontier, en)
        intro_ok = all(s.get('kind') == 'intro' and s.get('finalized') for s in self.segments if s.get('kind') == 'intro')
        if not intro_ok:
            return round(frontier, 2)
        if frontier >= (self.dur - 0.15 if self.dur else 1e9):
            frontier = self.dur
        return round(frontier, 2)

    # ---------- 追加 & 发布 ----------
    def _append_lines(self, new_lines):
        # W79-LongMix：名单行不过滤会经 survival_hint 直通上屏，此处做最后一道统一防线
        new_lines = [x for x in (new_lines or []) if not _is_credit_line_enh(_line_text(x))]
        merged, added = merge_append_only(self.lines, new_lines, float(self.cfg['min_line_gap']), self.dur)
        if not added:
            return []
        self.lines = merged
        self._times = [float(x[0]) for x in merged]
        return added

    def _publish(self, final=False):
        stable = self._compute_stable_until()
        lines_changed = self.lines != self._published_lines
        stable_changed = abs(stable - self._published_stable) > 0.01
        if not lines_changed and not stable_changed:
            return False
        prev = self._published_lines
        prev_stable = self._published_stable
        delta = compute_delta(prev, self.lines)
        if lines_changed:
            self.version += 1
            self.stats['versions'] = self.version
        if not self.stats.get('first_lyric_wall') and self.lines:
            delay = round(self._now() - self.started_at, 3)
            self.stats['first_lyric_wall'] = delay
            self.stats['first_lyric_delay_sec'] = delay
            self.stats['first_lyric_playhead'] = round(self.playhead, 2)
            cover = max(float(x[0]) for x in self.lines)
            self.stats['first_lyric_ahead_sec'] = round(cover - self.playhead, 2)
        self._published_lines = [list(x) for x in self.lines]
        self._published_stable = stable
        self.stable_until = stable
        # 稳定性自检：已发布稳定前缀不应被改动（append-only 保证）
        if lines_changed and delta.get('op') == 'replace_tail' and prev_stable > 0.5:
            rf = delta.get('replace_tail_from')
            if rf is not None and rf < prev_stable - 0.05:
                self.degraded_reasons.append('stable_prefix_rewritten')
        self._emit({
            'type': 'long_mix_delta', 'version': self.version, 'delta': delta,
            'lines_changed': bool(lines_changed), 'stable_until': stable,
            'lines_count': len(self.lines), 'partial': not self.done,
            'playhead': round(self.playhead, 2), 'covered_to': self._display_ready_to(),
        })
        return True

    def _emit_segment(self, seg):
        self._emit({'type': 'long_mix_segment', 'segment': self._seg_public(seg),
                    'version': self.version, 'playhead': round(self.playhead, 2)})

    def _maybe_checkpoint(self, force=False):
        fn = self.deps.get('store_save')
        if not fn:
            return
        now_v = self._now()
        if not force and (now_v - self._last_checkpoint_at) < float(self.cfg['checkpoint_every_sec']):
            return
        try:
            fn(self.key, self.export_state())
            self.stats['checkpoints'] += 1
            self._last_checkpoint_at = now_v
        except Exception:
            pass

    # ---------- 识曲 / 取原词 ----------
    def _lyric_for(self, name, seg, dur_hint=None):
        fn = self.deps.get('lyric_for')
        if not fn or not name:
            return None
        if dur_hint is None:
            en = _fnum(seg.get('end'), self.dur) if isinstance(seg, dict) else self.dur
            st = _fnum(seg.get('start'), 0.0) if isinstance(seg, dict) else 0.0
            dur_hint = max(30.0, en - st) if en and en > st else 240.0
        t0 = self._now()
        try:
            lines = fn(self.item, str(name), float(dur_hint))
        except Exception:
            lines = None
        t1 = self._now()
        self._sync_clock()
        cost = max(0.0, t1 - t0)
        self.stats['lyric_for_calls'] += 1
        self.stats['lyric_for_wall_sec'] = round(self.stats['lyric_for_wall_sec'] + cost, 3)
        if cost > 0:
            self.est_seg_overhead = round(0.8 * self.est_seg_overhead + 0.2 * cost, 3) if self.stats['lyric_for_calls'] > 1 else round(0.3 + 0.7 * cost, 3)
        clean = _clean_candidate_lines(lines)
        return clean if clean else None

    def _call_identify(self, seg, asr_lines, hint, use_prefix=True):
        fn = self.deps.get('identify')
        if not fn:
            return {'ok': False, 'error': 'no_identifier'}
        if use_prefix:
            lines_use = self._prefix_lines(asr_lines, int(self.cfg['identify_max_lines']), float(self.cfg['identify_max_span']))
        else:
            lines_use = [list(x) for x in (asr_lines or [])[:60]]
        remaining = self.names[self.name_cursor:] if self.names else []
        t0 = self._now()
        try:
            ident = fn(self.item, self._seg_public(seg), lines_use, self.tier, str(hint or seg.get('name_hint') or ''),
                       list(remaining))
        except Exception as e:
            ident = {'ok': False, 'error': str(e)[:100]}
        t1 = self._now()
        self._sync_clock()
        cost = max(0.0, t1 - t0)
        self.stats['identify_calls'] += 1
        self.stats['identify_wall_sec'] = round(self.stats['identify_wall_sec'] + cost, 3)
        if cost > 0:
            if self.stats['identify_calls'] > 1:
                self.est_seg_overhead = round(0.7 * self.est_seg_overhead + 0.3 * cost, 3)
            else:
                self.est_seg_overhead = round(cost, 3)
        if not isinstance(ident, dict):
            return {'ok': False, 'error': 'identify返回异常'}
        if not ident.get('ok'):
            return {'ok': False, 'error': str(ident.get('error') or 'no_match')[:100]}
        return ident

    def _identify_segment(self, seg, asr_lines, allow_retry=True):
        """识曲并取原词 LRC（结果缓存到 seg['cand_lines'] / seg['lyric_name']）。"""
        if seg.get('cand_lines'):
            return {'name': seg.get('lyric_name') or seg.get('name_hint') or '', 'lines': seg['cand_lines']}
        hint = seg.get('name_hint') or ''
        ident = None
        if self.deps.get('identify') and allow_retry:
            seg['id_attempts'] = int(seg.get('id_attempts') or 0) + 1
            ident = self._call_identify(seg, asr_lines, hint, use_prefix=True)
        if ident and ident.get('ok'):
            name = str(ident.get('name') or hint or '').strip()
            cand = _clean_candidate_lines(ident.get('lines') or []) or None
            if not cand and name:
                cand = self._lyric_for(name, seg)
            seg['lyric_name'] = name
            seg['score'] = _fnum(ident.get('score'), 0.0)
            seg['source'] = str(ident.get('source') or 'identify')
            if cand:
                seg['cand_lines'] = cand
                return {'name': name, 'lines': cand, 'score': seg['score']}
        # 歌单名兜底
        if hint and self.deps.get('lyric_for'):
            cand = self._lyric_for(hint, seg)
            if cand:
                seg['lyric_name'] = hint
                seg['score'] = max(_fnum(seg.get('score'), 0.0), 0.5)
                seg['source'] = seg.get('source') or 'playlist_hint'
                seg['cand_lines'] = cand
                return {'name': hint, 'lines': cand, 'score': seg['score']}
        if hint and not self.deps.get('identify') and not self.deps.get('lyric_for'):
            seg['lyric_name'] = hint
            seg['source'] = seg.get('source') or 'hint_only'
        return {'name': hint, 'lines': None, 'score': 0.0}

    # ---------- 对齐参数 / 连唱拆分 ----------
    def _align_opts(self):
        _plat = bool(getattr(self, '_asr_platform', False))
        return {
            'allow_scale': bool(self.cfg['allow_scale']) and self.tier != 'survival',
            'scale_range': tuple(self.cfg['align_scale_range']),
            # W84：B站平台AI字幕作为证据时文本噪声大（同音错字多），降低相似/覆盖率门槛，
            # 仍要求至少 2 个可靠锚点并只截取命中区间，以保留原词并定位实际被唱的片段。
            'match_sim': (0.50 if _plat else float(self.cfg['align_match_sim'])),
            'min_matched': int(self.cfg['align_min_matched']),
            'min_ratio': (0.08 if _plat else float(self.cfg['align_min_ratio'])),
            'min_line_gap': float(self.cfg['min_line_gap']),
            # 平台AI字幕噪声大：绝不把其错字当原词插入最终歌词（只用于定位锚点/匹配原词）
            'fill_interior_asr': (False if _plat else bool(self.cfg['align_fill_interior_asr'])),
        }

    def _do_align(self, seg, cand_lines, asr_lines, win_start, win_end, partial):
        aligner = self.deps.get('align')
        opts = self._align_opts()
        if aligner:
            try:
                fit = aligner(self.item, self._seg_public(seg), [list(x) for x in cand_lines],
                              [list(x) for x in asr_lines], self.tier, bool(partial), dict(opts))
                if not isinstance(fit, dict):
                    fit = {'lines': [], 'degraded': True, 'error': 'align_format'}
                fit.setdefault('degraded', not bool(fit.get('lines')))
                self.stats['align_calls'] = self.stats.get('align_calls', 0) + 1
                return fit
            except Exception as e:
                return {'lines': [], 'degraded': True, 'error': str(e)[:100]}
        return fit_lrc_to_asr(cand_lines, asr_lines, win_start, win_end, opts)

    def _try_split_segment(self, seg, fit, asr_lines):
        """连唱/无静音换歌检测：前缀已识别的歌在尾部出现长段不匹配人声且能被识别为另一首歌 → 拆分。"""
        if seg.get('timed') or self.timed_fixed or self.no_auto_segments:
            return False
        if seg.get('split_done'):
            return False
        last_m = fit.get('last_matched_t')
        if last_m is None:
            return False
        trail = [l for l in asr_lines
                 if l[0] > float(last_m) + 1.2 and _valid_lyric_text(_line_text(l))]
        if len(trail) < 3:
            return False
        span = trail[-1][0] - trail[0][0]
        if span < float(self.cfg['switch_min_span']):
            return False
        # 节流：尾部行数没明显增长就不重复识曲
        last_cnt = int(seg.get('split_last_count') or 0)
        if last_cnt and len(trail) <= last_cnt and abs(trail[0][0] - float(seg.get('split_last_t') or trail[0][0])) < 0.1:
            return False
        seg['split_last_count'] = len(trail)
        seg['split_last_t'] = round(float(trail[0][0]), 2)
        if not self.deps.get('identify'):
            return False
        cur_name = seg.get('lyric_name') or seg.get('name_hint') or ''
        prefix = self._prefix_lines(trail, int(self.cfg['identify_max_lines']), float(self.cfg['identify_max_span']))
        remaining = self.names[self.name_cursor:] if self.names else []
        t0 = self._now()
        try:
            ident = self.deps['identify'](self.item, self._seg_public(seg), prefix, self.tier, cur_name, list(remaining))
        except Exception:
            ident = {'ok': False}
        t1 = self._now()
        self._sync_clock()
        cost = max(0.0, t1 - t0)
        self.stats['identify_calls'] += 1
        self.stats['identify_wall_sec'] = round(self.stats['identify_wall_sec'] + cost, 3)
        if cost > 0:
            self.est_seg_overhead = round(0.75 * self.est_seg_overhead + 0.25 * cost, 3)
        if not isinstance(ident, dict) or not ident.get('ok'):
            return False
        new_name = str(ident.get('name') or '').strip()
        score = _fnum(ident.get('score'), 0.0)
        if not new_name or new_name == cur_name or score < float(self.cfg['switch_min_score']):
            return False
        first_t = float(trail[0][0])
        boundary = max(float(seg['start']) + 5.0, first_t - 0.45)
        old_end = _fnum(seg.get('end'), self.dur)
        if boundary >= old_end - 2.0:
            return False
        old_sealed = bool(seg.get('sealed'))
        seg['end'] = round(boundary, 2)
        seg['sealed'] = True
        seg['finalized'] = False
        seg['split_done'] = True
        hint = ''
        if self.names and self.name_cursor < len(self.names):
            hint = self.names[self.name_cursor]
            self.name_cursor += 1
        new_seg = self._new_segment(boundary, old_end, old_sealed, name_hint=hint)
        # 若识别返回了原词，直接带入，减少一次识曲
        cand = _clean_candidate_lines(ident.get('lines') or []) or None
        if cand:
            new_seg['cand_lines'] = cand
            new_seg['lyric_name'] = new_name
            new_seg['score'] = score
            new_seg['source'] = str(ident.get('source') or 'identify')
        pos = self.segments.index(seg) if seg in self.segments else len(self.segments) - 1
        self.segments.insert(pos + 1, new_seg)
        self._reindex_segments()
        self._emit({'type': 'long_mix_segment_split', 'from_sid': seg.get('sid'), 'new_sid': new_seg.get('sid'),
                    'boundary': round(boundary, 2), 'new_name': new_name, 'score': round(score, 3),
                    'continuous': True, 'playhead': round(self.playhead, 2)})
        return True

    # ---------- full / fast 片段处理 ----------
    def _finish_segment(self, seg, cov_end, low=False, skip_reason=''):
        seg['proc_cov'] = max(_fnum(seg.get('proc_cov'), -1.0), _fnum(cov_end, 0.0))
        seg['finalized'] = True
        seg['sealed'] = True
        has = bool(self._lines_in_window(seg['start'], _fnum(seg.get('end'), self.dur)))
        seg['status'] = 'done' if has else 'skipped'
        if not has and skip_reason:
            seg['error'] = seg.get('error') or skip_reason
        seg['low_confidence'] = bool(seg.get('low_confidence') or low)
        seg['updates'] = int(seg.get('updates') or 0) + 1
        seg['lines_count'] = len(self._lines_in_window(seg['start'], _fnum(seg.get('end'), self.dur)))
        if seg['status'] == 'done':
            self.stats['segments_done'] += 1
        else:
            self.stats['segments_skipped'] += 1
        if seg['low_confidence']:
            self.stats['low_confidence_segments'] += 1
        if seg.get('asr_only'):
            self.stats['asr_only_segments'] += 1
        self._publish()
        self._emit_segment(seg)
        self._maybe_checkpoint(force=True)

    def _partial_span(self, seg, cov_end):
        return max(0.0, float(cov_end) - float(seg['start']))
    # ---------- W43：分段级 LLM 找词辅助（可选，默认关） ----------
    def _llm_assist_cfg(self):
        base = dict(DEFAULT_CONFIG.get('llm_assist') or {})
        cur = self.cfg.get('llm_assist')
        if isinstance(cur, dict):
            base.update(cur)
        elif isinstance(cur, bool):
            base['enabled'] = bool(cur)
        return base

    def _llm_note(self, reason, res=None, trigger='', sid=''):
        """记录最近一次 LLM 辅助尝试的原因/模型信息（只读诊断用，不改变原有回退行为）。"""
        cur = getattr(self, '_llm_last', None)
        if not isinstance(cur, dict):
            cur = {}
            self._llm_last = cur
        cur['reason'] = str(reason or '')
        if trigger:
            cur['trigger'] = str(trigger)
        if sid:
            cur['sid'] = str(sid)
        if isinstance(res, dict):
            cur['provider'] = str(res.get('provider') or cur.get('provider') or '')
            cur['provider_label'] = str(res.get('provider_label') or cur.get('provider_label') or '')
            cur['model'] = str(res.get('model') or cur.get('model') or '')
            cur['engine'] = str(res.get('engine') or cur.get('engine') or '')
            cur['error_code'] = str(res.get('error_code') or '')
            cur['error'] = str(res.get('error') or '')[:160]

    def _llm_payload(self):
        """把本次长混剪任务的 LLM 辅助使用情况整理成可回传/可缓存的字段。"""
        try:
            cfg = self._llm_assist_cfg()
        except Exception:
            cfg = {}
        st = getattr(self, '_llm_last', None)
        st = st if isinstance(st, dict) else {}
        used = int(self._llm_assist_ok or 0)
        return {
            'enabled': bool(cfg.get('enabled')),
            'provider_cfg': str(cfg.get('provider') or 'auto'),
            'used': bool(used > 0),
            'segments_assisted': used,
            'segment_sids': sorted(str(x) for x in (self._llm_assist_used or set())),
            'calls': int(self._llm_assist_calls or 0),
            'wall_sec': round(float(self._llm_assist_wall or 0.0), 2),
            'provider': str(st.get('provider') or ''),
            'provider_label': str(st.get('provider_label') or ''),
            'model': str(st.get('model') or ''),
            'engine': str(st.get('engine') or ''),
            'last_trigger': str(st.get('trigger') or ''),
            'last_reason': str(st.get('reason') or ''),
            'last_error': str(st.get('error') or ''),
            'last_error_code': str(st.get('error_code') or ''),
            'budget_sec': _fnum(cfg.get('budget_sec'), 0.0),
            'max_segments': int(cfg.get('max_segments') or 0),
            'min_asr_lines': int(cfg.get('min_asr_lines') or 0),
        }

    def _llm_assist_try(self, seg, asr_lines, seg_start, win_end, trigger):
        """分段级 LLM 找词兜底：成功且护栏通过返回 [[t,text],...]，否则返回 None（外层完全走原分支）。"""
        try:
            cfg = self._llm_assist_cfg()
            if not cfg.get('enabled'):
                self._llm_note('disabled', None, trigger, str(seg.get('sid') or ''))
                return None
            fn = self.deps.get('llm_assist')
            if not fn:
                self._llm_note('deps_missing', None, trigger, str(seg.get('sid') or ''))
                return None
            if trigger == 'identify_failed' and not cfg.get('on_identify_failed', True):
                self._llm_note('trigger_disabled', None, trigger, str(seg.get('sid') or ''))
                return None
            if trigger == 'align_degraded' and not cfg.get('on_align_degraded', True):
                self._llm_note('trigger_disabled', None, trigger, str(seg.get('sid') or ''))
                return None
            if len(asr_lines or []) < int(cfg.get('min_asr_lines') or 0):
                self._llm_note('insufficient_asr', None, trigger, str(seg.get('sid') or ''))
                return None
            sid = str(seg.get('sid') or ('seg_%s' % seg.get('idx')))
            cached = seg.get('llm_assist_lines')
            cov = _fnum(seg.get('llm_assist_cov'), -1.0)
            if cached and float(win_end) <= cov + 2.5:
                return [list(x) for x in cached]
            if cached and int(seg.get('llm_assist_calls') or 0) >= 2:
                return [list(x) for x in cached]
            tried = seg.get('llm_assist_tried')
            if isinstance(tried, list) and trigger in tried and not cached:
                return None
            budget = _fnum(cfg.get('budget_sec'), 0.0)
            if budget > 0 and self._llm_assist_wall >= budget:
                self._llm_note('budget_exhausted', None, trigger, sid)
                return None
            max_segs = int(cfg.get('max_segments') or 0)
            if sid not in self._llm_assist_used and max_segs > 0 and len(self._llm_assist_used) >= max_segs:
                self._llm_note('max_segments_reached', None, trigger, sid)
                return None
            if not isinstance(tried, list):
                tried = []
                seg['llm_assist_tried'] = tried
            if trigger not in tried:
                tried.append(trigger)
            seg['llm_assist_calls'] = int(seg.get('llm_assist_calls') or 0) + 1
            opts = {
                'enabled': True, 'trigger': trigger,
                'provider': cfg.get('provider'),
                'timeout_sec': (float(cfg.get('timeout_sec')) if cfg.get('timeout_sec') else None),
                'max_tokens': (int(cfg.get('max_tokens')) if cfg.get('max_tokens') else None),
                'seg_start': round(float(seg_start), 2), 'win_end': round(float(win_end), 2),
            }
            t0 = self._now()
            try:
                res = fn(self.item, self._seg_public(seg), [list(x) for x in (asr_lines or [])], opts)
            except Exception:
                res = None
            t1 = self._now()
            self._sync_clock()
            wall = max(0.0, t1 - t0)
            self._llm_assist_calls += 1
            self._llm_assist_wall = round(self._llm_assist_wall + wall, 3)
            if not isinstance(res, dict) or not res.get('ok'):
                if isinstance(res, dict):
                    self._llm_note('bridge_%s' % (str(res.get('error_code') or '') or 'not_ok'), res, trigger, sid)
                else:
                    self._llm_note('bridge_no_response', None, trigger, sid)
                return None
            guard = res.get('guard')
            if not isinstance(guard, dict):
                self._llm_note('bridge_bad_guard', res, trigger, sid)
                return None
            try:
                escape = int(guard.get('escape', -1))
                accepted = int(guard.get('accepted') or 0)
            except Exception:
                self._llm_note('bridge_bad_guard', res, trigger, sid)
                return None
            if escape != 0:
                self._llm_note('guard_escape', res, trigger, sid)
                return None
            if accepted < int(cfg.get('min_accepted_lines') or 1):
                self._llm_note('guard_low_accept', res, trigger, sid)
                return None
            clean = _clean_candidate_lines(res.get('lines'))
            clean = [x for x in clean if float(seg_start) - 1.5 <= float(x[0]) <= float(win_end) + 1.5]
            if not clean:
                self._llm_note('empty_in_window', res, trigger, sid)
                return None
            chosen = res.get('chosen') if isinstance(res.get('chosen'), dict) else {}
            track_name = str(chosen.get('track_name') or '').strip()
            if track_name and not seg.get('lyric_name'):
                seg['lyric_name'] = track_name
            seg['origin_source'] = 'llm_assist'
            seg['llm_assist_lines'] = [list(x) for x in clean]
            seg['llm_assist_cov'] = round(float(win_end), 2)
            seg['llm_assist'] = {
                'trigger': trigger, 'provider': res.get('provider') or '',
                'model': res.get('model') or '', 'chosen': chosen,
                'guard': {'raw_proposed': guard.get('raw_proposed'), 'accepted': accepted,
                          'rejected': guard.get('rejected'), 'escape': escape},
                'elapsed_sec': res.get('elapsed_sec'),
                'needs_manual_review': bool(res.get('needs_manual_review')),
            }
            self._llm_assist_used.add(sid)
            self._llm_assist_ok += 1
            self._llm_note('used', res, trigger, sid)
            self._emit({'type': 'long_mix_llm_assist', 'sid': sid, 'trigger': trigger,
                        'provider': res.get('provider') or '', 'lines': len(clean),
                        'accepted': accepted, 'escape': escape, 'wall_sec': round(wall, 2)})
            return clean
        except Exception:
            return None

    # ---------- W53：简介/评论区歌名 → LLM 分析 + ASR 多证据 → 歌单顺序/时间轴 ----------
    def _meta_songid_cfg(self):
        base = dict(DEFAULT_CONFIG.get('meta_songid') or {})
        cur = self.cfg.get('meta_songid')
        if isinstance(cur, dict):
            base.update(cur)
        elif isinstance(cur, bool):
            base['enabled'] = bool(cur)
        return base

    def _meta_songid_payload(self):
        """把 W53 工作流结果整理为可回传/可缓存的字段（不含 prompt 原文）。"""
        res = getattr(self, '_meta_songid_res', None)
        if not isinstance(res, dict):
            diag = getattr(self, '_meta_songid_diag', None) or {}
            return {'enabled': bool(self._meta_songid_cfg().get('enabled')), 'used': False,
                    'reason': str(diag.get('reason') or 'not_run')}
        return {
            'enabled': bool(res.get('enabled', True)),
            'used': bool(res.get('used')),
            'ok': bool(res.get('ok')),
            'source': str(res.get('source') or 'meta_songid'),
            'fallback': str(res.get('fallback') or ''),
            'timeline_ok': bool(res.get('timeline_ok')),
            'timeline_source': str(res.get('timeline_source') or ''),
            'asr_support_ratio': round(_fnum(res.get('asr_support_ratio'), 0.0), 3),
            'names': list(res.get('names') or []),
            'timed': [list(x) for x in (res.get('timed') or [])],
            'segments': [dict(x) for x in (res.get('segments') or []) if isinstance(x, dict)],
            'evidence': dict(res.get('evidence') or {}),
            'llm': dict(res.get('llm') or {}),
            'note': str(res.get('note') or ''),
            'elapsed_sec': res.get('elapsed_sec'),
            'adopted': str((getattr(self, '_meta_songid_diag', None) or {}).get('adopted') or ''),
        }

    def _assign_ordered_hints(self):
        """给已存在的待处理分段（ASR 缓存提前聚类出的）按顺序补歌名提示：只补空 hint，不动已产出分段。"""
        if not self.names or self.timed_fixed or self.no_auto_segments:
            return
        segs = [s for s in self.segments if s.get('kind', 'song') == 'song' and not s.get('name_hint')
                and not s.get('finalized') and not s.get('updates') and not s.get('lines')]
        segs.sort(key=lambda s: float(s.get('start') or 0.0))
        idx = 0
        for s in segs:
            if idx >= len(self.names):
                break
            s['name_hint'] = self.names[idx]
            idx += 1
        self.name_cursor = max(int(self.name_cursor or 0), idx)

    def _apply_timed_playlist(self, timed):
        """用「元数据+LLM+ASR 融合时间轴」替换初始歌单分段（仅当尚未产出任何歌词行时；否则不动）。"""
        rows = []
        for x in (timed or []):
            try:
                if isinstance(x, dict):
                    t = _fnum(x.get('start', x.get('t', -1.0)), -1.0)
                    nm = str(x.get('title') or x.get('name') or '').strip()
                else:
                    t = _fnum(x[0], -1.0)
                    nm = str(x[1] if len(x) > 1 else '').strip()
            except Exception:
                continue
            if t < 0 or not nm:
                continue
            if self.dur and t > self.dur + 1.0:
                continue
            rows.append([round(float(t), 2), nm])
        if len(rows) < 2:
            return False
        segs = build_timed_segments(rows, self.dur, self.cfg)
        if len([s for s in segs if s.get('kind') != 'intro']) < 2:
            return False
        if any(s.get('finalized') or s.get('lines') or s.get('updates') for s in self.segments):
            return False
        self.playlist_mode = 'timed'
        self.playlist_source = '简介/评论区歌名 + LLM 分析 + ASR 证据（meta_songid）'
        self.names = []
        self.name_cursor = 0
        self.timed_fixed = True
        new_segments = []
        for s in segs:
            seg = self._new_segment(s['start'], s['end'], True, name_hint=s.get('name_hint') or '',
                                    timed=True, kind=s.get('kind') or 'song')
            if s.get('kind') == 'intro':
                seg['status'] = 'skipped'
                seg['finalized'] = True
            new_segments.append(seg)
        self.segments = new_segments
        self._reindex_segments()
        return True

    def _meta_songid_stage(self):
        """W53：在歌单初始化与 ASR 缓存载入之后运行（只增强/补全；显式时间轴不动；失败静默回退原逻辑）。"""
        cfg = self._meta_songid_cfg()
        self._meta_songid_diag = {'enabled': bool(cfg.get('enabled')), 'used': False, 'adopted': ''}
        if self.done or self.timed_fixed:
            self._meta_songid_diag['reason'] = 'already_timed_or_done'
            return
        if not cfg.get('enabled'):
            self._meta_songid_diag['reason'] = 'disabled'
            return
        fn = self.deps.get('meta_songid')
        if not callable(fn):
            self._meta_songid_diag['reason'] = 'deps_missing'
            return
        opts = dict(cfg)
        opts.update({'mode': 'long_mix', 'force': True, 'dur': round(float(self.dur), 2),
                     'playlist_mode': self.playlist_mode})
        t0 = self._now()
        try:
            res = fn(self.item, [list(x) for x in self.asr_lines], opts)
        except Exception:
            res = None
        t1 = self._now()
        self._sync_clock()
        wall = max(0.0, t1 - t0)
        if not isinstance(res, dict):
            self._meta_songid_diag['reason'] = 'no_result'
            return
        self._meta_songid_res = res
        self.stats['meta_songid_wall_sec'] = round(_fnum(self.stats.get('meta_songid_wall_sec'), 0.0) + wall, 3)
        if not res.get('ok') or not res.get('used'):
            self._meta_songid_diag.update({'reason': str(res.get('fallback') or 'not_used'),
                                           'ok': bool(res.get('ok'))})
            return
        self._meta_songlist = [dict(x) for x in (res.get('songs') or []) if isinstance(x, dict)]
        self._llm_order = [str(x.get('title') or '') for x in self._meta_songlist if x.get('title')]
        adopted = ''
        timed = res.get('timed') or []
        if res.get('timeline_ok') and isinstance(timed, list) and len(timed) >= 2:
            if self._apply_timed_playlist(timed):
                adopted = 'timed'
        if not adopted:
            names = [str(x).strip() for x in (res.get('names') or []) if str(x).strip()]
            if len(names) >= 2 and self.playlist_mode in ('none', 'dynamic'):
                self.playlist_mode = 'ordered'
                self.names = names[:64]
                self.name_cursor = 0
                self.playlist_source = '简介/评论区歌名 + LLM 分析 + ASR 证据'
                self._assign_ordered_hints()
                adopted = 'ordered'
            elif len(names) >= 2 and self.playlist_mode == 'ordered' and self.names and len(names) > len(self.names):
                # 已有有序歌单：仅当原歌单是新歌单子集时补全（保守，不改既有顺序）
                old_norm = [norm_text(x) for x in self.names]
                new_norm = [norm_text(x) for x in names]
                if all(x in new_norm for x in old_norm):
                    self.names = names[:64]
                    self.playlist_source = (self.playlist_source or '') + ' + meta_songid 补全'
                    adopted = 'ordered_extended'
        self._meta_songid_diag.update({'used': bool(adopted), 'adopted': adopted or 'none',
                                       'reason': str(res.get('note') or '')[:160]})
        if adopted:
            self._emit({'type': 'long_mix_meta_songid', 'key': self.key, 'adopted': adopted,
                        'songs': len(self._meta_songlist), 'playlist_mode': self.playlist_mode})

    def _lyric_mode(self):
        """W91：长串烧歌词取舍模式。'excerpt'（默认，人声证据裁剪）| 'full'（旧版整首原词按段铺，回退用）。"""
        try:
            m = str(self.cfg.get('lyric_mode') or os.environ.get('BM_LONGMIX_LYRIC_MODE') or '').strip().lower()
        except Exception:
            m = ''
        return 'full' if m in ('full', 'legacy', 'hint', 'hint_full', 'pre_w85', 'survival_hint') else 'excerpt'

    def _run_sung_excerpt_segment(self, seg):
        """统一的人声证据裁剪入口（survival / sealed 普通段共用）：只保留真唱到的原词行，零硬铺外推。"""
        pool_fn = self.deps.get('excerpt_pool')
        if not pool_fn or seg.get('finalized') or seg.get('_ex_done'):
            return False
        st = float(seg['start'])
        en = _fnum(seg.get('end'), self.dur)
        ev_raw = [x for x in self.asr_lines if st - 3.0 <= _line_t(x) <= en + 3.0]
        if len(ev_raw) < 2:
            return False
        seg_ev = []
        for x in ev_raw:
            t0 = _line_t(x)
            t1 = _line_given_end(x)
            if t1 <= t0 + 0.05:
                t1 = t0 + _est_line_dur(_line_text(x))
            seg_ev.append([round(t0, 2), _line_text(x), round(t1, 2)])
        hint = str(seg.get('name_hint') or seg.get('lyric_name') or '').strip()
        pool = []
        try:
            pool = pool_fn(self.item, hint, seg_ev, max(20.0, en - st)) or []
        except Exception:
            pool = []
        if not pool and seg.get('cand_lines'):
            pool = [{'title': hint, 'pid': 'lyric_for', 'lines': seg['cand_lines']}]
        best, fit = pick_sung_excerpt_from_candidates(pool, seg_ev, st, en, hint)
        if not best or fit is None:
            return False
        # W54：原词候选对本段人声证据覆盖过低（版本不对/改词/识别失败）→ 改用本段 ASR 原句，宁填勿漏
        try:
            _ev_n = int(fit.get('ev_valid') or 0)
            if _ev_n >= 4 and (int(fit.get('matched') or 0) < max(2, int(0.25 * _ev_n)) or float(fit.get('cov_t') or 0.0) < 0.35):
                seg['_ex_done'] = True
                seg['asr_only'] = True
                seg['sung_excerpt'] = False
                seg['cand_lines'] = best.get('lines')
                seg['lyric_name'] = str(best.get('title') or hint)
                seg['source'] = 'sung_excerpt_low_to_asr'
                seg['score'] = _fnum(fit.get('cov_t'), 0.0)
                seg['info'] = {'matched': fit.get('matched'), 'out_count': 0, 'cov_t': fit.get('cov_t'),
                               'conf': fit.get('conf'), 'fallback': 'asr_only_low_excerpt'}
                _asr_fb = clean_asr_lines([[x[0], x[1], x[2]] for x in seg_ev], st, en,
                                          {'min_line_gap': float(self.cfg['min_line_gap'])})
                seg['lines'] = [[round(float(t), 2), str(tx)] for t, tx in _asr_fb][:400]
                seg['info']['out_count'] = len(seg['lines'])
                if seg['lines']:
                    self._append_lines(seg['lines'])
                if 'excerpt_low_to_asr' not in self.degraded_reasons:
                    self.degraded_reasons.append('excerpt_low_to_asr')
                self._finish_segment(seg, max(en, _fnum(seg.get('end'), en)), low=True, skip_reason='')
                return True
        except Exception:
            pass
        seg['_ex_done'] = True
        lines = [[t, tx] for t, tx in (fit.get('lines') or []) if st - 0.6 <= t <= en + 0.4]
        seg['asr_only'] = False
        seg['sung_excerpt'] = True
        seg['cand_lines'] = best.get('lines')
        seg['lyric_name'] = str(best.get('title') or hint)
        seg['source'] = 'sung_excerpt:' + str(best.get('pid') or '')
        seg['score'] = _fnum(fit.get('cov_t'), 0.0)
        seg['info'] = {'matched': fit.get('matched'), 'out_count': fit.get('out_count'),
                       'cov_t': fit.get('cov_t'), 'conf': fit.get('conf')}
        seg['lines'] = [[round(float(t), 2), str(tx)] for t, tx in lines][:400]
        if lines:
            self._append_lines(lines)
        low = bool(fit.get('matched', 0) < 2 and fit.get('ev_valid', 0) >= 5)
        self._finish_segment(seg, max(en, _fnum(seg.get('end'), en)), low=low,
                             skip_reason='' if lines else 'no_sung_lyric_matched')
        return True

    def _process_segment(self, seg):
        seg_start = float(seg['start'])
        seg_end = _fnum(seg.get('end'), self.dur)
        sealed = bool(seg.get('sealed'))
        cov_end = self._coverage_end(seg_start, seg_end if sealed else None)
        if not sealed:
            cov_end = min(cov_end, self.dur)
        limit_end = seg_end if sealed else max(seg_start, cov_end)
        if cov_end <= _fnum(seg.get('proc_cov'), -1.0) + 0.35:
            if not (sealed and not seg.get('finalized') and cov_end >= seg_end - 0.65):
                return False
        asr_all = self._collect_asr_lines_in(seg_start - 0.5, limit_end + 0.5)
        asr_lines = [l for l in asr_all if seg_start - 0.3 <= l[0] <= limit_end + 0.3]
        partial = bool(not sealed or cov_end < seg_end - 0.55)
        win_end = limit_end
        if not asr_lines:
            if partial:
                seg['proc_cov'] = cov_end
                return True
            self._finish_segment(seg, cov_end, low=False, skip_reason='segment_no_vocal')
            return True
        if sealed and self._lyric_mode() != 'full' and self._run_sung_excerpt_segment(seg):
            return True
        # 1) 识曲 + 原词
        llm_lines = None   # W43：LLM 找词成功时的最终对齐行（None 表示未启用/未通过）
        cand_lines = seg.get('cand_lines')
        if not cand_lines and not seg.get('asr_only'):
            attempts = int(seg.get('id_attempts') or 0)
            allow_retry = attempts < int(self.cfg['max_attempts'])
            res_id = self._identify_segment(seg, asr_lines, allow_retry=allow_retry)
            cand_lines = res_id.get('lines')
            if not cand_lines and not seg.get('asr_only'):
                _llm_ready = bool((not partial) or (
                    attempts >= int(self.cfg['max_attempts']) and
                    self._partial_span(seg, cov_end) >= float(self.cfg['partial_fallback_sec'])))
                if _llm_ready:
                    llm_lines = self._llm_assist_try(seg, asr_lines, seg_start, win_end, 'identify_failed')
                if llm_lines:
                    pass  # W43：LLM 找词成功且护栏通过，跳过识曲回退，下方直接采用
                elif partial:
                    seg['proc_cov'] = cov_end
                    # 先给重试机会（等下一块 ASR 覆盖）；重试耗尽且覆盖已足够长才回退 ASR 原句
                    if (attempts >= int(self.cfg['max_attempts']) and
                            self._partial_span(seg, cov_end) >= float(self.cfg['partial_fallback_sec'])):
                        seg['asr_only'] = True
                    else:
                        return True
                else:
                    if len(asr_lines) >= 1:
                        seg['asr_only'] = True
                        if 'identify_fallback_asr' not in self.degraded_reasons:
                            self.degraded_reasons.append('identify_fallback_asr')
                    else:
                        self._finish_segment(seg, cov_end, low=True, skip_reason='no_lyric_no_asr')
                        return True
        # 2) 对齐
        low = False
        info = {}
        if llm_lines:
            lines = llm_lines
            info = {'degraded': False, 'asr_only': False, 'matched': 0, 'source': 'llm_assist', 'mode': 'llm_assist'}
            low = False
        elif seg.get('asr_only'):
            lines = clean_asr_lines(asr_lines, seg_start, win_end, {'min_line_gap': float(self.cfg['min_line_gap'])})
            info = {'degraded': True, 'asr_only': True, 'matched': 0}
            low = True
        else:
            fit = self._do_align(seg, cand_lines, asr_lines, seg_start, win_end, partial)
            # 2.1 连唱拆分检测
            if fit.get('matched', 0) >= 1 and fit.get('last_matched_t') is not None:
                if self._try_split_segment(seg, fit, asr_lines):
                    seg_end = _fnum(seg.get('end'), self.dur)
                    win_end = min(win_end, seg_end)
                    sealed = True
                    partial = False
                    asr_lines = [l for l in asr_lines if l[0] <= win_end + 0.3]
                    fit = self._do_align(seg, cand_lines, asr_lines, seg_start, win_end, False)
            if fit.get('lines') and not fit.get('degraded'):
                lines = fit['lines']
                low = False
            else:
                lines = []
                _llm_b = None
                if (not partial) or (self._partial_span(seg, cov_end) >= float(self.cfg['partial_fallback_sec'])):
                    _llm_b = self._llm_assist_try(seg, asr_lines, seg_start, win_end, 'align_degraded')
                if _llm_b:
                    lines = _llm_b
                    info = {'degraded': False, 'asr_only': False, 'matched': 0, 'source': 'llm_assist', 'mode': 'llm_assist'}
                    low = False
                elif partial:
                    if self._partial_span(seg, cov_end) >= float(self.cfg['partial_fallback_sec']):
                        seg['asr_only'] = True
                        lines = clean_asr_lines(asr_lines, seg_start, win_end, {'min_line_gap': float(self.cfg['min_line_gap'])})
                        low = True
                    else:
                        seg['proc_cov'] = cov_end
                        return True
                else:
                    # 封口收尾兜底：ASR 原句优先 → 比例定位 → 放弃
                    if len(asr_lines) >= 1:
                        lines = clean_asr_lines(asr_lines, seg_start, win_end, {'min_line_gap': float(self.cfg['min_line_gap'])})
                        seg['asr_only'] = True
                        low = True
                        reason = 'align_fallback_asr' if cand_lines else 'identify_fallback_asr'
                        if reason not in self.degraded_reasons:
                            self.degraded_reasons.append(reason)
                    elif cand_lines and seg.get('name_hint'):
                        lines = []
                        low = True
                    else:
                        lines = []
                        low = True
            if info.get('source') != 'llm_assist':
                info = fit
        # 3) 追加（append-only：已显示行不变）
        self._append_lines(lines)
        seg['proc_cov'] = cov_end
        seg['updates'] = int(seg.get('updates') or 0) + 1
        seg['info'] = _compact_fit_info(info)
        seg['low_confidence'] = bool(seg.get('low_confidence') or low)
        seg['lines'] = [[round(float(t), 2), str(txt)] for t, txt in lines][:400]
        if seg.get('low_confidence'):
            pass
        # 4) 收尾或保持开放
        if not partial:
            self._finish_segment(seg, cov_end, low=low)
            return True
        seg['status'] = 'running'
        seg['lines_count'] = len(self._lines_in_window(seg_start, win_end))
        self._publish()
        self._emit_segment(seg)
        self._maybe_checkpoint()
        return True

    def _pick_segment_full(self):
        best = None
        best_key = None
        ph = self.playhead
        for s in self.segments:
            if s.get('kind') == 'intro':
                continue
            if s.get('finalized') or s.get('status') in ('done', 'skipped', 'failed'):
                continue
            seg_start = float(s['start'])
            seg_end = _fnum(s.get('end'), self.dur)
            sealed = bool(s.get('sealed'))
            cov = self._coverage_end(seg_start, seg_end if sealed else None)
            if not sealed:
                cov = min(cov, self.dur)
            need_cov = cov > _fnum(s.get('proc_cov'), -1.0) + 0.35
            can_finalize = sealed and not s.get('finalized') and cov >= seg_end - 0.65
            if not (need_cov or can_finalize):
                continue
            if seg_start <= ph <= max(seg_end, seg_start + 0.1):
                # 在播片段（开放尾段优先于已封口待收尾）最优先
                key = (0 if not sealed else 0.5, seg_start)
            elif seg_start <= ph:
                key = (1, seg_start)
            else:
                key = (2, seg_start)
            if best is None or key < best_key:
                best, best_key = s, key
        return best

    # ---------- 降级：survival / emergency ----------
    def _set_tier(self, new_tier, reason=''):
        old = self.tier
        if new_tier not in TIERS or new_tier == old:
            return False
        if _tier_index(new_tier) >= _tier_index(old):
            return False  # 只降不升，避免抖动
        self.tier = new_tier
        self.degraded_reasons.append('%s->%s' % (reason or 'degrade', new_tier))
        self.tier_history.append({
            'wall': round(self._now() - self.started_at, 2), 'playhead': round(self.playhead, 1),
            'from': old, 'to': new_tier, 'reason': reason or '',
        })
        self.stats['tier_changes'] += 1
        if new_tier == 'survival':
            self.survival_inited = False
            self.no_auto_segments = True
            for s in self.segments:
                if not s.get('sealed'):
                    s['sealed'] = True
                    s['finalized'] = False
                    s['provisional_seal'] = True
        self._emit({'type': 'long_mix_tier', 'from': old, 'to': new_tier, 'reason': reason or '',
                    'playhead': round(self.playhead, 2)})
        return True

    def _energy_boundaries(self, start, end):
        fn = self.deps.get('energy_boundaries')
        if not fn:
            return []
        try:
            rows = fn(self.item, float(start), float(end))
        except Exception:
            rows = None
        out = []
        for x in (rows or []):
            try:
                if isinstance(x, dict):
                    a = _fnum(x.get('start', x.get('a')), 0.0)
                    b = _fnum(x.get('end', x.get('b')), 0.0)
                else:
                    a, b = _fnum(x[0], 0.0), _fnum(x[1], 0.0)
            except Exception:
                continue
            if b <= a:
                continue
            if b < start - 1.0 or a > end + 1.0:
                continue
            out.append([max(start, a), min(end, b)])
        out.sort(key=lambda r: r[0])
        return out

    def _snap_cuts(self, ideal, energy, lo, hi):
        min_song = float(self.cfg['min_song_sec'])
        gaps = [((a + b) * 0.5, a, b) for a, b in energy]
        out = []
        prev = lo
        n = len(ideal)
        for i, pos in enumerate(ideal):
            win = 25.0
            if n > 1:
                spacing = abs(ideal[1] - ideal[0]) if n >= 2 else 0.0
                win = max(6.0, min(30.0, spacing * 0.32))
            cut = pos
            best = None
            for mid, a, b in gaps:
                d = abs(mid - pos)
                if d <= win and (best is None or d < best[0]):
                    best = (d, mid)
            if best is not None:
                cut = best[1]
            cut = max(prev + min_song, min(hi - min_song, cut))
            cut = round(cut, 2)
            if cut <= prev + 1.0:
                cut = round(min(hi - 1.0, prev + min_song), 2)
            out.append(cut)
            prev = cut
        return out

    def _avg_finalized_dur(self):
        vals = []
        for s in self.segments:
            if s.get('kind') == 'intro':
                continue
            if s.get('finalized') or s.get('status') == 'done':
                st = _fnum(s.get('start'), 0.0)
                en = _fnum(s.get('end'), self.dur)
                if en - st >= float(self.cfg['min_song_sec']) * 0.6:
                    vals.append(en - st)
        if not vals:
            return 0.0
        return sum(vals) / float(len(vals))

    def _survival_cursor(self):
        cur = 0.0
        for s in self.segments:
            if s.get('kind') == 'intro':
                continue
            cur = max(cur, _fnum(s.get('end'), 0.0))
        cur = max(cur, self._frontier_ranges(0.0) if not self.segments else cur)
        return min(self.dur, cur)

    def _add_planned_segment(self, a, b, hint=''):
        a = max(0.0, round(float(a), 2))
        b = min(self.dur, round(float(b), 2))
        if b - a < 1.0:
            return None
        seg = self._new_segment(a, b, True, name_hint=hint)
        seg['planned'] = True
        self.segments.append(seg)
        self._reindex_segments()
        return seg

    def _init_survival_plan(self):
        if self.survival_inited:
            return
        self.survival_inited = True
        self.no_auto_segments = True
        if self.timed_fixed:
            return
        cursor = self._survival_cursor()
        # 修复：已有 ASR 缓存覆盖全片（例如 38 首长混音复用旧 ASR）时，frontier 不能当作已切段进度；
        # 有序歌单/多曲名场景应从 0 开始按歌名规划整段，再逐段用缓存 ASR 对齐，避免只切出末尾 1 段。
        # W79-Iter2：只要尚未规划任何分段，就从 0 开始；ASR 前沿只代表识别进度，不代表已切段进度
        if not [x for x in self.segments if x.get('kind') != 'intro']:
            cursor = 0.0
        if cursor >= self.dur - 2.0:
            return
        region = self.dur - cursor
        energy = self._energy_boundaries(cursor, self.dur)
        remaining_names = self.names[self.name_cursor:] if self.names else []
        min_song = float(self.cfg['min_song_sec'])
        if remaining_names:
            # W79-LongMix：优先解析歌名前缀的 mm:ss 真实时间戳（跨小时进位），替代等分 264.97s
            timed_named = []
            prev_mmss = -1
            ts_re = __import__('re').compile(r'^\s*(\d{1,2})\s*[:：]\s*(\d{2})\s+(.+)$')
            raw_named = []
            for nm in remaining_names:
                m = ts_re.match(nm)
                if m:
                    raw_named.append((int(m.group(1)) * 60 + int(m.group(2)), m.group(3).strip()))
            # 省略了小时位的 mm:ss：用「前段歌数 × 平均歌长」估计起始小时，再按回绕进位
            avg_step = self.dur / float(max(1, len(remaining_names)))
            hour = max(0, int(round((avg_step * (len(remaining_names) - len(raw_named)) - raw_named[0][0]) / 3600.0))) if raw_named else 0
            for v, nm in raw_named:
                if v < prev_mmss - 30:
                    hour += 1
                prev_mmss = v
                timed_named.append((hour * 3600 + v, nm))
            if len(timed_named) >= 3 and timed_named[0][0] > 30:
                prefix_n = len(remaining_names) - len(timed_named)
                first_ts = timed_named[0][0]
                bounds = []
                for i in range(prefix_n):
                    a = cursor + (first_ts - cursor) * i / float(prefix_n)
                    b = cursor + (first_ts - cursor) * (i + 1) / float(prefix_n)
                    hint = __import__('re').sub(r'^\s*\d{1,3}\s*[.、)）:：]?\s*', '', remaining_names[i]).strip()
                    bounds.append((a, b, hint))
                for i, (t, nm) in enumerate(timed_named):
                    a = t
                    b = timed_named[i + 1][0] if i + 1 < len(timed_named) else self.dur
                    bounds.append((a, b, nm))
                for a, b, hint in bounds:
                    if b > a + 1.0:
                        self._add_planned_segment(a, b, hint)
                        self.name_cursor += 1
                return
            n = len(remaining_names)
            avg_prev = self._avg_finalized_dur()
            ideal_step = region / float(n)
            if avg_prev > 10.0 and 0.45 * avg_prev <= ideal_step <= 1.8 * avg_prev:
                step = avg_prev
            else:
                step = ideal_step
            ideal = [cursor + step * (i + 1) for i in range(n - 1)]
            ideal = [min(self.dur - min_song, max(cursor + min_song, x)) for x in ideal]
            cuts = self._snap_cuts(ideal, energy, cursor, self.dur) if n > 1 else []
            bounds = []
            prev = cursor
            for c in cuts:
                bounds.append((prev, c))
                prev = c
            bounds.append((prev, self.dur))
            # 保证第 n 段收在 dur：如果 snap 后段数不足，合并/截断
            if len(bounds) > n:
                bounds = bounds[:n - 1] + [(bounds[n - 1][0], self.dur)]
            if len(bounds) < n:
                # 名字多过切点：按剩余时间补切
                while len(bounds) < n:
                    last_a = bounds[-1][1] if bounds else cursor
                    bounds.append((last_a, self.dur))
            for i, (a, b) in enumerate(bounds):
                hint = remaining_names[i] if i < len(remaining_names) else ''
                if hint:
                    self.name_cursor += 1
                    hint = __import__('re').sub(r'^\s*\d{1,2}\s*[:：]\s*\d{2}\s*', '', hint).strip()
                if b > a + 1.0:
                    self._add_planned_segment(a, b, hint)
            return
        # 无歌单：能量静音边界优先，其次固定窗口/历史均长
        avg_prev = self._avg_finalized_dur()
        step = avg_prev if avg_prev >= 40.0 else float(self.cfg['survival_guess_sec'])
        cuts = []
        if energy:
            prev = cursor
            for a, b in energy:
                mid = (a + b) * 0.5
                if mid - prev >= min_song and self.dur - mid >= min_song:
                    cuts.append(round(mid, 2))
                    prev = mid
        if not cuts:
            x = cursor + step
            while x < self.dur - min_song * 0.8:
                cuts.append(round(x, 2))
                x += step
        prev = cursor
        for c in cuts:
            if c > prev + 1.0:
                self._add_planned_segment(prev, c, '')
                prev = c
        if self.dur > prev + 1.0:
            self._add_planned_segment(prev, self.dur, '')
        self._emit({'type': 'long_mix_survival_plan', 'segments': len(self.segments),
                    'from': round(cursor, 2), 'energy_gaps': len(energy)})

    def _pick_survival_segment(self):
        pending = [s for s in self.segments
                   if s.get('kind') != 'intro' and not (s.get('finalized') or s.get('status') in ('done', 'skipped', 'failed'))]
        if not pending:
            return None
        ph = self.playhead

        def key(s):
            st = float(s.get('start') or 0.0)
            en = _fnum(s.get('end'), self.dur)
            if st <= ph <= en:
                return (0, st)
            if st < ph:
                return (1, st)
            return (2, st)
        pending.sort(key=key)
        return pending[0]

    def _process_survival_segment(self, seg):
        seg_start = float(seg['start'])
        seg_end = _fnum(seg.get('end'), self.dur)
        if self.deps.get('excerpt_pool') and self._lyric_mode() != 'full':
            if self._run_sung_excerpt_segment(seg):
                return
            # 间奏/无人声（证据行 <2）或原词候选未过实唱置信核验：本段留空封口，宁缺勿错
            seg['lyric_name'] = seg.get('lyric_name') or seg.get('name_hint') or ''
            self._finish_segment(seg, seg_end, low=False, skip_reason='no_reliable_sung_match')
            return
        hint = seg.get('name_hint') or ''
        cand = seg.get('cand_lines')
        name = seg.get('lyric_name') or ''
        score = _fnum(seg.get('score'), 0.0)
        source = seg.get('source') or ''
        low = False
        info = {}

        def _asr_in():
            return [l for l in self._collect_asr_lines_in(seg_start - 0.4, seg_end + 0.4)
                    if seg_start - 0.3 <= l[0] <= seg_end + 0.3]

        asr_lines = _asr_in()
        if not cand and not seg.get('asr_only'):
            # 1) 元数据歌单：有歌名优先直接取原词，零 ASR 逐步完成
            if hint and self.deps.get('lyric_for') and not seg.get('_hint_tried'):
                c = self._lyric_for(hint, seg)
                seg['_hint_tried'] = True
                if c:
                    cand = c
                    name = hint
                    score = max(score, 0.6)
                    source = source or 'survival_hint'
            # 2) 无歌名/歌名取词失败：短探测 ASR（非 emergency）
            if not cand and not self.emergency and not seg.get('probed') and self.deps.get('asr_transcribe'):
                _probe = 18.0 if _fnum(self.stats.get('asr_wall_sec'), 0.0) > float(self.cfg['survival_asr_budget_sec']) else float(self.cfg['survival_probe_sec'])
                p_end = min(seg_end, seg_start + _probe)
                if p_end > seg_start + 2.0:
                    res, _cost = self._transcribe(seg_start, p_end, 'survival')
                    if res.get('cancelled') or self._is_aborted():
                        return
                    seg['probed'] = True
                    if res.get('ok'):
                        self._ingest_asr_lines(res.get('lines') or [], seg_start, p_end)
                        self._add_range(seg_start, p_end)
                        if res.get('lang'):
                            self.asr_lang = str(res.get('lang'))
                        asr_lines = _asr_in()
                    else:
                        self.asr_fail_total += 1
                        self.stats['asr_fail'] += 1
                        self._emit({'type': 'long_mix_asr_error', 'range': [seg_start, p_end],
                                    'error': str(res.get('error') or '')[:80]})
            if self._is_aborted():
                return
            # 3) 内容识曲
            if not cand and not self.emergency and self.deps.get('identify') and (asr_lines or hint):
                seg['id_attempts'] = int(seg.get('id_attempts') or 0) + 1
                ident = self._call_identify(seg, asr_lines, hint, use_prefix=False)
                if ident.get('ok'):
                    name = str(ident.get('name') or name or hint).strip()
                    score = _fnum(ident.get('score'), 0.0)
                    source = str(ident.get('source') or 'identify')
                    cand = _clean_candidate_lines(ident.get('lines') or []) or None
                    if not cand and name:
                        cand = self._lyric_for(name, seg)
            # 4) 兜底：再试一次歌单名取词
            if not cand and hint and self.deps.get('lyric_for') and not seg.get('_hint_tried'):
                c = self._lyric_for(hint, seg)
                seg['_hint_tried'] = True
                if c:
                    cand = c
                    name = name or hint
                    score = max(score, 0.5)
                    source = source or 'survival_hint'
            if cand:
                seg['cand_lines'] = cand
        lines = []
        if cand and not seg.get('asr_only'):
            asr_lines = _asr_in()
            if asr_lines:
                opts = self._align_opts()
                opts['allow_scale'] = False
                fit = self._do_align(seg, cand, asr_lines, seg_start, seg_end, False)
                # W79-LongMix 首句前向保护：offset 把候选首句推到窗口前，而 ASR 在窗头有未匹配人声时，按 ASR 首行反推 offset
                if fit.get('lines') and not fit.get('degraded') and cand:
                    off = _fnum(fit.get('offset'), 0.0)
                    if off + float(cand[0][0]) < seg_start - 0.05 and asr_lines:
                        first_asr = float(asr_lines[0][0])
                        # 候选首句被负偏移推出窗口，但 ASR 窗头已有实证人声 → 用 ASR 首行重锚候选首行
                        if seg_start - 0.5 <= first_asr < seg_start + 60.0:
                            fit['offset'] = round(first_asr - float(cand[0][0]), 3)
                            fit['first_line_guard'] = True
                if fit.get('lines') and not fit.get('degraded'):
                    lines = fit['lines']
                    low = False
                    # W79-LongMix：接入 R1 字符级强制起点重估（0.04s/题、0 token、applied=False 自动回退）
                    try:
                        import lyric_align_refine as _lar
                        chars = self.asr_chars or []
                        seg_chars = [c for c in chars if seg_start - 0.5 <= _fnum(c[1], -1) <= seg_end + 0.5]
                        if len(seg_chars) >= 30 and lines:
                            rr = _lar.retime_lines(lines, seg_chars, old_starts=[float(x[0]) for x in lines],
                                                   duration=seg_end, profile='strict', min_chars=30)
                            if rr.get('applied') and rr.get('lines'):
                                lines = [[round(float(x[0]), 2), x[1]] for x in rr['lines']]
                                seg['r1_refined'] = True
                    except Exception:
                        pass
                    info = fit
                else:
                    # W81：精确时间轴目录（timed_fixed）下 ASR 对齐失败时，优先把候选原词的原始时间轴
                    # 平移到本段精确起点（保留完整原词，避免用 ASR 误字替代或整段均分错位）。
                    _used_shift = False
                    if self.timed_fixed and cand:
                        try:
                            _shift = seg_start + 0.4 - float(cand[0][0])
                            _shifted = [[round(float(t) + _shift, 2), txt] for t, txt in cand]
                            _shifted = [x for x in _shifted if seg_start - 0.5 <= x[0] <= seg_end + 0.5]
                            if len(_shifted) >= 3:
                                lines = _shifted
                                seg['timed_shift'] = True
                                _used_shift = True
                        except Exception:
                            _used_shift = False
                    if not _used_shift:
                        if self.timed_fixed:
                            # 有精确分段起点：保留原词文本，比例铺在精确段内；绝不把B站AI错字当最终歌词
                            lines = []
                        else:
                            # 非精确时间轴：对齐失败时用真实 ASR 实证行，避免把候选原词硬铺满整窗
                            asr_clean = clean_asr_lines(asr_lines, seg_start, seg_end,
                                                        {'min_line_gap': float(self.cfg['min_line_gap'])})
                            if len(asr_clean) >= 3:
                                lines = asr_clean
                                source = source or 'asr_fallback'
                                seg['asr_only'] = True
                            else:
                                lines = []
                    info = fit
                    low = True
                    self.timeline_suspect = True
            else:
                lines = []
                low = True
                self.timeline_suspect = True
        elif asr_lines:
            lines = clean_asr_lines(asr_lines, seg_start, seg_end, {'min_line_gap': float(self.cfg['min_line_gap'])})
            low = True
            seg['asr_only'] = True
            self.timeline_suspect = True
            source = source or 'asr_probe'
        if lines:
            self._append_lines(lines)
            seg['lines'] = [[round(float(t), 2), str(tx)] for t, tx in lines][:400]
            seg['status'] = 'done'
            self.stats['segments_done'] += 1
            low_here = low or seg.get('low_confidence')
            if low_here:
                self.stats['low_confidence_segments'] += 1
            if seg.get('asr_only'):
                self.stats['asr_only_segments'] += 1
        else:
            seg['status'] = 'skipped'
            seg['error'] = seg.get('error') or ('无可用歌词/人声' if not seg.get('probed') else '探测未识出歌曲')
            self.stats['segments_skipped'] += 1
        seg['lyric_name'] = name or hint
        seg['score'] = round(score, 3)
        seg['source'] = source
        seg['info'] = _compact_fit_info(info)
        seg['low_confidence'] = bool(seg.get('low_confidence') or low)
        seg['finalized'] = True
        seg['sealed'] = True
        seg['updates'] = int(seg.get('updates') or 0) + 1
        seg['lines_count'] = len(self._lines_in_window(seg_start, seg_end))
        self._publish()
        self._emit_segment(seg)
        self._maybe_checkpoint(force=True)

    # ---------- 降级估算与治理 ----------
    def _survival_pending_counts(self):
        meta_cnt = 0
        probe_cnt = 0
        for s in self.segments:
            if s.get('kind') == 'intro':
                continue
            if s.get('finalized') or s.get('status') in ('done', 'skipped', 'failed'):
                continue
            has_meta = bool(s.get('name_hint') or s.get('cand_lines') or s.get('lyric_name'))
            if not has_meta:
                # 该计划段窗口内已有 ASR 行也可免探测
                st = _fnum(s.get('start'), 0.0)
                en = _fnum(s.get('end'), self.dur)
                has_meta = len(self._collect_asr_lines_in(st - 0.3, en + 0.3)) >= 2
            if has_meta or self.timed_fixed or self.emergency:
                meta_cnt += 1
            else:
                probe_cnt += 1
        if self.timed_fixed or self.no_auto_segments:
            return meta_cnt, probe_cnt, 0.0
        cursor = self._survival_cursor()
        region = max(0.0, self.dur - cursor)
        if region <= 1.0:
            return meta_cnt, probe_cnt, 0.0
        remaining_names = self.names[self.name_cursor:] if self.names else []
        min_song = float(self.cfg['min_song_sec'])
        if remaining_names:
            meta_cnt += len(remaining_names)
            return meta_cnt, probe_cnt, 0.0
        avg = self._avg_finalized_dur()
        step = avg if avg >= 40.0 else float(self.cfg['survival_guess_sec'])
        step = max(min_song, step)
        n = max(1, int(math.ceil(region / step)))
        probe_cnt += n
        return meta_cnt, probe_cnt, region

    def _estimate_remaining_for(self, tier):
        """估算当前到完成还需要的墙钟时间（秒），用于判断「拼得比播得快」。"""
        tol_min = 0.2
        if tier in ('full', 'fast'):
            covered = self._covered_total()
            dead = self._dead_total()
            uncovered = max(0.0, self.dur - covered - dead)
            asr_cost = uncovered * self.est_rtf
            pending = [s for s in self.segments
                       if s.get('kind') != 'intro' and not (s.get('finalized') or s.get('status') in ('done', 'skipped', 'failed'))]
            n_new = int(math.ceil(uncovered / max(60.0, float(self.cfg['survival_guess_sec']) * 0.85))) if uncovered > 5.0 else 0
            seg_cost = (len(pending) + n_new) * max(tol_min, self.est_seg_overhead)
            return asr_cost + seg_cost
        meta_cnt, probe_cnt, _region = self._survival_pending_counts()
        probe_sec = float(self.cfg['survival_probe_sec'])
        if self.emergency:
            probe_sec = min(probe_sec, 12.0)
        meta_cost = meta_cnt * max(0.15, self.est_seg_overhead)
        probe_cost = probe_cnt * (probe_sec * self.est_rtf + max(0.15, self.est_seg_overhead))
        return meta_cost + probe_cost

    def _current_lag(self):
        """当前播放头相对歌词就绪度的滞后（秒）：正在等待的片段已等待多久。"""
        ph = self.playhead
        best = 0.0
        for s in self.segments:
            if s.get('kind') == 'intro':
                continue
            st = float(s.get('start') or 0.0)
            en = _fnum(s.get('end'), self.dur)
            if st <= ph + 0.3 and en >= ph - 0.3:
                if s.get('finalized') or s.get('status') in ('done', 'skipped', 'failed'):
                    return 0.0
                # 开放/流式片段只要已处理覆盖到播放头（已发布行覆盖到 proc_cov），就不算滞后
                proc = _fnum(s.get('proc_cov'), -1.0)
                if s.get('updates') and proc >= ph - 0.5:
                    return 0.0
                # 片段已有已发布歌词覆盖播放头附近（回填重算/尾段收尾期间仍可正常显示），也不算滞后
                seg_lines = s.get('lines') or []
                if seg_lines:
                    ts = [_fnum(x[0], -1.0) for x in seg_lines if len(x) >= 2]
                    if ts and min(ts) <= ph + 1.2 and max(ts) >= ph - 9.0:
                        return 0.0
                return max(0.0, ph - max(st, min(proc, ph)) if proc > st else ph - st)
        return best

    def _govern(self):
        if self.done or self.dur <= 0:
            return
        now = self._now()
        playback_remaining = max(0.0, self.dur - self.playhead) / max(self.rate, 0.01)
        over_tol = float(self.cfg['overrun_tolerance_sec'])
        est = self._estimate_remaining_for(self.tier)
        overrun = est > playback_remaining + over_tol
        lag = self._current_lag()
        lag_exceed = False
        if lag > float(self.cfg['max_lag_sec']):
            if self.stats.get('first_lyric_wall') is not None or self.playhead >= float(self.cfg['first_grace_sec']):
                lag_exceed = True
        if not overrun and not lag_exceed:
            return
        # 逐级降级直到预测可在播放结束前完成
        guard = 0
        while guard < 6 and (overrun or lag_exceed):
            # 已经出现「播放头明显领先歌词」：连续 ASR 再快也追不上，直接进入 survival 轻量模式
            if lag_exceed and self.tier != 'survival':
                self._set_tier('survival', 'lag')
                guard += 1
                lag_exceed = False
                est = self._estimate_remaining_for(self.tier)
                overrun = est > playback_remaining + over_tol
                continue
            if self.tier != 'survival':
                nxt = _lower_tier(self.tier)
                if not nxt:
                    break
                self._set_tier(nxt, 'projected_overrun')
                guard += 1
                est = self._estimate_remaining_for(self.tier)
                overrun = est > playback_remaining + over_tol
                lag_exceed = False
                continue
            # 已是 survival 仍不达标：有元数据路径时进入 emergency（跳过探测/识曲）；纯动态则保留短探测
            if not self.emergency and self._can_emergency():
                self.emergency = True
                if 'survival_emergency' not in self.degraded_reasons:
                    self.degraded_reasons.append('survival_emergency')
                self._emit({'type': 'long_mix_tier', 'from': 'survival', 'to': 'survival_emergency',
                            'reason': 'lag' if lag_exceed else 'projected_overrun',
                            'playhead': round(self.playhead, 2)})
                guard += 1
                est = self._estimate_remaining_for('survival')
                overrun = est > playback_remaining + over_tol
                lag_exceed = False
                if not overrun:
                    break
                continue
            break

    def _can_emergency(self):
        """是否可进入「零 ASR 探测」的元数据极简模式（只有存在歌单/时间戳/已有候选时才安全）。"""
        if self.timed_fixed or self.names:
            return True
        pending = [s for s in self.segments
                   if s.get('kind') != 'intro' and not (s.get('finalized') or s.get('status') in ('done', 'skipped', 'failed'))]
        if not pending:
            return True
        return all(s.get('name_hint') or s.get('cand_lines') or s.get('asr_only') for s in pending)

    # ---------- 主循环 ----------
    def tick(self):
        """推进一个最小工作单元（一次 ASR 分块 / 一个片段处理 / 一次降级检查）。"""
        with self._lock:
            if self._is_aborted():
                return self.snapshot()
            self._ticks += 1
            self.stats['ticks'] = self._ticks
            self._sync_clock()
            if self.done:
                return self.snapshot()
            if self.dur <= 0:
                self.error = '缺少视频时长'
                self.done = True
                self._finished = True
                self._emit({'type': 'long_mix_error', 'error': self.error})
                return self.snapshot()
            try:
                self._step()
            except Exception as e:
                self.error = '调度异常：%s' % str(e)[:160]
                self.done = True
                self._finished = True
                self._emit({'type': 'long_mix_error', 'error': self.error})
                return self.snapshot()
            self._sync_clock()
            if not self.done:
                self._govern()
                self._check_done()
            self._maybe_checkpoint()
            return self.snapshot()

    def _run_clip_workflow(self):
        """W87 剪辑歌曲串烧工作流：复用 mashup_lyric.compose_mashup（ASR 逐句归属原词 + 锚点吸附）。
        失败时自动回退既有完整长混剪路径，不新增线程/定时器。"""
        if self._clip_done:
            return
        self._clip_done = True
        try:
            self._emit({'type': 'clip_medley_start', 'key': self.key, 'duration': round(self.dur, 2)})
        except Exception:
            pass
        res = None
        try:
            import medley_clip as _mc
            res = _mc.compute_clip(self.item, deps=self.deps, emit=self._emit)
        except Exception as _e:
            res = {'ok': False, 'error': str(_e)[:120]}
        if not isinstance(res, dict) or not res.get('ok') or not res.get('lines'):
            self._emit({'type': 'clip_medley_fallback', 'key': self.key,
                        'reason': str((res or {}).get('error') or '')[:120]})
            self.medley_workflow = 'full'
            return
        # W110（P1-1）：clip 工作流产出若主要是未匹配原词的裸 ASR 兜底句（原词命中占比 <35%），
        # 不得直接当 tier='full' 完成上屏；回退完整长混分段流程（_init_playlist 的 segments/timed 歌单仍在），
        # 收尾时再过 _try_platform_sub_fallback 质量闸，避免谐音错词盖过正确字幕。
        _cst = res.get('mashup_stats') or {}
        _cn_tot = len(res.get('lines') or [])
        _cn_orig = int(_cst.get('orig_lines') or 0)
        _cn_fb = int(_cst.get('asr_fallback_lines') or 0)
        if ('orig_lines' in _cst or 'asr_fallback_lines' in _cst) and _cn_tot >= int(self.cfg.get('clip_min_lines', 8)) and (
                _cn_orig / float(max(1, _cn_tot))) < float(self.cfg.get('clip_min_orig_ratio', 0.35)):
            self.stats['clip_low_match'] = {'orig_lines': _cn_orig, 'asr_fallback_lines': _cn_fb,
                                           'total': _cn_tot, 'avg_sim': _cst.get('avg_sim')}
            self._emit({'type': 'clip_medley_reject_low_orig', 'key': self.key,
                        'orig_lines': _cn_orig, 'total': _cn_tot})
            self.medley_workflow = 'full'
            return
        self._clip_result = res
        self.lines = [[round(float(t), 2), str(tx)] for t, tx in res['lines']]
        self._times = [x[0] for x in self.lines]
        self.version = 0
        self.tier = 'full'
        self.degraded_reasons = []
        self.timeline_suspect = False
        self.survival_inited = True
        self.segments = []
        for ms in (res.get('segments') or []):
            st = _fnum(ms.get('start'), 0.0)
            en = _fnum(ms.get('end'), self.dur)
            if en <= st:
                en = min(self.dur, st + 1.0)
            seg = self._new_segment(st, en, True, name_hint=str(ms.get('name') or ''), timed=True, kind='song')
            seg['finalized'] = True
            seg['sealed'] = True
            seg['status'] = 'done' if int(ms.get('lines_count') or 0) > 0 else 'skipped'
            seg['source'] = 'clip_mashup'
            seg['lyric_name'] = str(ms.get('name') or '')
            seg['lines_count'] = int(ms.get('lines_count') or 0)
            seg['score'] = 1.0
            self.segments.append(seg)
        if not self.segments:
            seg = self._new_segment(0.0, self.dur, True, name_hint='', timed=True, kind='song')
            seg['finalized'] = True
            seg['sealed'] = True
            seg['status'] = 'done'
            seg['source'] = 'clip_mashup'
            seg['lines_count'] = len(self.lines)
            self.segments.append(seg)
        self._reindex_segments()
        self.stats['segments_done'] = sum(1 for s in self.segments if s.get('status') == 'done')
        self.stats['segments_skipped'] = sum(1 for s in self.segments if s.get('status') == 'skipped')
        self.playlist_source = self.playlist_source or '剪辑串烧（多歌混剪工作流）'
        self._finish()

    def _step(self):
        if self.done:
            return
        # V2：与 V1 __init__ 相对顺序一致——先完成歌单/整条曲库/复用初始化，再走 clip/full 分流；
        # 区别仅在于整体移到后台 tick 线程执行，start 请求线程零联网零等待。
        self._ensure_inited()
        if self.done:
            return
        if self.medley_workflow == 'clip':
            self._run_clip_workflow()
            return
        if self.tier in ('full', 'fast'):
            # 跳转/播放头落在未识别区：先识别落点区间，尽快出当前歌词
            if self.playhead > 0.5 and not self._is_covered_any(self.playhead):
                nxt = self._next_asr_range()
                if nxt is not None:
                    self._run_asr_chunk(nxt[0], nxt[1])
                    return
            # 优先把已就绪的片段（尤其是首曲/在播片段）拼出来，再继续后台 ASR 铺后路
            seg = self._pick_segment_full()
            if seg is not None:
                self._process_segment(seg)
                return
            nxt = self._next_asr_range()
            if nxt is not None:
                self._run_asr_chunk(nxt[0], nxt[1])
                return
            if not self._coverage_full():
                # 有 dead 区间无法完整覆盖，或分块已穷尽：降级后由 survival 补齐
                self._set_tier('survival', 'asr_incomplete')
                return
            return
        # survival / emergency
        if not self.survival_inited:
            self._init_survival_plan()
        seg = self._pick_survival_segment()
        if seg is not None:
            self._process_survival_segment(seg)
            return

    def _check_done(self):
        if self.done:
            return True
        if self.timed_fixed:
            segs = [s for s in self.segments if s.get('kind') != 'intro']
            if not segs:
                self._finish()
                return True
            if all(s.get('finalized') or s.get('status') in ('done', 'skipped', 'failed') for s in segs):
                self._finish()
                return True
            return False
        if self.tier in ('full', 'fast') and not self.no_auto_segments:
            if self._coverage_full():
                unfin = [s for s in self.segments
                         if s.get('kind') != 'intro' and not (s.get('finalized') or s.get('status') in ('done', 'skipped', 'failed'))]
                if not unfin and all(bool(s.get('sealed')) for s in self.segments):
                    self._finish()
                    return True
            return False
        if self.survival_inited:
            segs = [s for s in self.segments if s.get('kind') != 'intro']
            if all(s.get('finalized') or s.get('status') in ('done', 'skipped', 'failed') for s in segs):
                self._finish()
                return True
        return False

    def _guard_head_gap(self, min_gap=30.0):
        """W92 收尾守卫（缺句治理）：若 ASR 有明确唱段、但首段/首行歌词之前有大空洞
        （如评论区歌单比例定位把开头 0~240s 整块丢了），用头部 ASR 实证行兜底补一段，
        避免「整块开头无词」。只补明显空洞（>min_gap 秒），正常结果零影响。
        返回补入行数（0=未触发）。"""
        if not getattr(self, 'asr_lines', None) or not getattr(self, 'segments', None):
            return 0
        song_segs = [s for s in self.segments if s.get('kind', 'song') == 'song']
        if not song_segs:
            return 0
        first_start = min(float(s.get('start') or 0.0) for s in song_segs)
        if first_start < min_gap:
            return 0
        head_raw = [x for x in self.asr_lines if float(x[0]) < first_start - 2.0]
        if not head_raw:
            return 0
        head_lines = clean_asr_lines(head_raw, 0.0, first_start,
                                     {'min_line_gap': float(self.cfg.get('min_line_gap', 0.2))})
        if len(head_lines) < 4:
            return 0
        covered = len([l for l in self.lines if float(l[0]) < first_start + 0.5])
        if covered >= max(3, int(len(head_lines) * 0.5)):
            return 0
        seg = self._new_segment(head_lines[0][0], first_start, True)
        seg['asr_only'] = True
        seg['low_confidence'] = True
        seg['status'] = 'done'
        seg['finalized'] = True
        seg['source'] = 'asr_fallback'
        seg['error'] = '头部空洞守卫：ASR 实证补洞'
        seg['lines'] = [[round(float(t), 2), str(tx)] for t, tx in head_lines][:400]
        seg['lines_count'] = len(seg['lines'])
        added = self._append_lines(seg['lines'])
        if not added:
            return 0
        self.segments.append(seg)
        self._reindex_segments()
        self.stats['asr_only_segments'] = int(self.stats.get('asr_only_segments') or 0) + 1
        self.stats['low_confidence_segments'] = int(self.stats.get('low_confidence_segments') or 0) + 1
        self.stats['head_gap_repaired'] = len(added)
        self._emit({'type': 'long_mix_head_gap_repaired', 'lines': len(added),
                    'from': round(float(seg['lines'][0][0]), 2), 'to': round(first_start, 2)})
        return len(added)

    def _raw_asr_line_ratio(self):
        """统计当前上屏行中落在「未匹配原词、裸 ASR 兜底段」里的行占比（用于 P1-1 质量闸）。"""
        if not self.lines or not self.segments:
            return 0.0
        spans = []
        for s in self.segments:
            src = str(s.get('source') or '')
            if (s.get('asr_only') or src in ('asr_fallback', 'sung_excerpt_low_to_asr')
                    or str(s.get('name_hint') or '') == '未归属'):
                st = float(s.get('start') or 0.0)
                en = _fnum(s.get('end'), self.dur)
                spans.append((st - 0.2, en + 0.2))
        if not spans:
            return 0.0
        n = sum(1 for x in self.lines if any(a <= float(x[0]) <= b for a, b in spans))
        return n / float(len(self.lines))

    def _try_platform_sub_fallback(self):
        """W110（P1-1）：收尾质量闸——长混结果大部分是无原词校对的本地 ASR 谐音句时，
        尝试拉取 B 站平台原声 CC/AI 字幕，并通过行数、语种与 ±6s 人声时间轴重合度（>=60%）三重核验后替换。
        只改文本来源取舍，不改长混已正确匹配原词的结果；任何失败静默保留原结果。"""
        if self.error or not self.lines or len(self.lines) < 6:
            return False
        if not self.cfg.get('platform_sub_fallback', True):
            return False
        # V4 修正（V3 在线实测捕获的误伤）：已通过入口原词占比闸的 clip 工作流结果（self._clip_result 非空）
        # 本身已按曲目匹配原词并覆盖多数曲目（实测 11 首串烧曲目覆盖 9/11），不能再被单条平台上传者字幕整体替换；
        # 平台字幕兜底只服务于未走通 clip 原词路径（如 clip 低原词占比被拒后回退 full 流程）的高裸 ASR 结果。
        if self._clip_result is not None:
            return False
        fn = self.deps.get('platform_subtitle')
        if not callable(fn):
            return False
        ratio = self._raw_asr_line_ratio()
        if ratio < float(self.cfg.get('platform_sub_asr_ratio', 0.4)):
            return False
        try:
            sub = fn(self.item)
        except Exception:
            sub = None
        if not isinstance(sub, dict) or sub.get('is_translate'):
            return False
        sub_lines = []
        for x in (sub.get('lines') or []):
            t = _line_t(x)
            tx = str(_line_text(x) or '').strip()
            nt = norm_text(tx)
            if t >= 0 and len(nt) >= 2 and not _is_credit_line_enh(tx):
                sub_lines.append([round(float(t), 2), tx])
        sub_lines.sort(key=lambda r: r[0])
        ded = []
        for x in sub_lines:
            if ded and abs(x[0] - ded[-1][0]) < 0.2 and x[1] == ded[-1][1]:
                continue
            ded.append(x)
        sub_lines = ded[:600]
        if len(sub_lines) < 15:
            return False

        def _cjk_ratio(txt_list):
            all_t = ''.join(txt_list or [])
            if not all_t:
                return 0.0
            cjk = sum(1 for ch in all_t if '\u4e00' <= ch <= '\u9fff')
            return cjk / float(len(all_t))

        asr_cjk = _cjk_ratio([_line_text(x) for x in (self.asr_lines or [])[:80]])
        sub_cjk = _cjk_ratio([x[1] for x in sub_lines[:80]])
        if asr_cjk >= 0.45 and sub_cjk < 0.25:
            self.stats['platform_sub_fallback_skip'] = 'lang_mismatch'
            return False
        voice_ts = [float(_line_t(x)) for x in (self.asr_lines or []) if _line_t(x) >= 0]
        if len(voice_ts) < 15:
            voice_ts = [float(x[0]) for x in self.lines]
        import bisect as _bs
        vts = sorted(set(round(v, 2) for v in voice_ts))
        hit = 0
        for t, _tx in sub_lines:
            i = _bs.bisect_left(vts, t - 6.0)
            if i < len(vts) and vts[i] <= t + 6.0:
                hit += 1
        fit = hit / float(len(sub_lines))
        if fit < 0.60:
            self.stats['platform_sub_fallback_skip'] = 'time_fit_low:%.3f' % fit
            return False
        prev_n = len(self.lines)
        out = sub_lines
        seg = self._new_segment(0.0, float(self.dur or (out[-1][0] + 5.0)), True, name_hint='平台原声字幕', timed=True, kind='song')
        seg['finalized'] = True
        seg['sealed'] = True
        seg['status'] = 'done'
        seg['lyric_name'] = ''
        seg['source'] = 'platform_sub_lm_gate'
        seg['lines_count'] = len(out)
        seg['score'] = 1.0
        seg['lines'] = [list(x) for x in out]
        self.segments = [seg]
        self._reindex_segments()
        self.lines = out
        self._times = [x[0] for x in out]
        self.tier = 'full'
        self._published_stable = 0.0
        self.stable_until = float(self.dur)
        self.playlist_source = ((self.playlist_source or '') + ' + 低质ASR改采B站原声字幕').strip(' +')
        if 'platform_sub_fallback' not in self.degraded_reasons:
            self.degraded_reasons.append('platform_sub_fallback')
        self.stats['platform_sub_fallback'] = {
            'prev_lines': prev_n, 'asr_only_ratio': round(ratio, 3), 'sub_lines': len(out),
            'time_fit': round(fit, 3), 'sub_match': str(sub.get('match') or ''),
        }
        self.stats['asr_only_segments'] = 0
        self.stats['low_confidence_segments'] = 0
        self._emit({'type': 'long_mix_platform_sub_fallback', 'key': self.key,
                    'lines': len(out), 'prev_lines': prev_n,
                    'asr_only_ratio': round(ratio, 3), 'time_fit': round(fit, 3)})
        return True

    def _finish(self):
        if self.done:
            return
        self.done = True
        self.done_at = self._now()
        try:
            self._guard_head_gap()
        except Exception:
            pass
        try:
            self._try_platform_sub_fallback()
        except Exception as _e_psf:
            self.stats['platform_sub_fallback_error'] = str(_e_psf)[:120]
        self._publish()
        wall = max(1e-6, self.done_at - self.started_at)
        self.stats['done_wall'] = round(wall, 3)
        self.stats['playhead_at_done'] = round(self.playhead, 2)
        pb_end = self.dur / max(self.rate, 0.01)
        self.stats['playback_end_wall'] = round(pb_end, 3)
        self.stats['completed_before_end'] = bool(wall <= pb_end + 1e-6)
        vmp = self.dur / wall
        self.stats['video_media_per_wall'] = round(vmp, 3)
        self.stats['speed_vs_playback'] = round(vmp / max(self.rate, 0.01), 3)
        self.stats['covered_ratio'] = round(self._display_ready_to() / self.dur, 3) if self.dur else 1.0
        self.stats['lines_count'] = len(self.lines)
        self.stats['emergency'] = bool(self.emergency)
        self.stats['tier_final'] = self.tier
        self.stats['timeline_suspect'] = bool(self.timeline_suspect)
        for s in self.segments:
            if s.get('status') == 'failed':
                self.stats['segments_failed'] += 1
        # 固化到档案/现有缓存（只在完成时写，避免部分结果污染）
        if not self._archived and not self.cached and self.deps.get('archive_put') and self.lines and not self._is_aborted():
            try:
                self.deps['archive_put'](self.item, self.get_result())
                self.stats['archive_puts'] += 1
                self._archived = True
            except Exception:
                pass
        self._maybe_checkpoint(force=True)
        self._finished = True
        self._emit({
            'type': 'long_mix_done', 'version': self.version, 'lines_count': len(self.lines),
            'state': self.result_state(), 'tier': self.tier, 'degraded': bool(self.degraded_reasons),
            'stats': dict(self.stats), 'stable_until': self.stable_until,
            'covered_to': self._display_ready_to(),
        })

    # ---------- 结果 / 状态 / 断点 ----------
    def result_state(self):
        if not self.done:
            return 'running'
        if self.error:
            return 'error'
        if (self.tier != 'full' or self.degraded_reasons or self.timeline_suspect or self.emergency
                or int(self.stats.get('low_confidence_segments') or 0) > 0
                or int(self.stats.get('asr_only_segments') or 0) > 0):
            return 'degraded'
        return 'done'

    def _stage_text(self):
        if self.done:
            if self.error:
                return '失败：' + self.error[:40]
            return '已完成（降级模式）' if self.result_state() == 'degraded' else '已完成'
        if self.tier == 'survival':
            pref = '轻量降级模式 · '
        elif self.tier == 'fast':
            pref = '快速模式 · '
        else:
            pref = ''
        if not self.lines and not self.segments:
            return pref + '识别音频与首曲'
        if not self.lines:
            return pref + '定位首曲人声'
        done_n = len([s for s in self.segments if s.get('status') in ('done', 'skipped')])
        seg_n = max(1, len(self.segments))
        cur = self._pick_segment_full() if self.tier in ('full', 'fast') and not self.no_auto_segments else None
        if cur:
            nm = cur.get('lyric_name') or cur.get('name_hint') or ''
            return pref + '拼接第 %d/%d 段%s' % (min(seg_n, done_n + 1), seg_n, ('：' + nm) if nm else '')
        return pref + '动态拼接歌词（已出 %d 句）' % len(self.lines)

    def get_result(self, final=None):
        """兼容现有歌词缓存结构的完整结果（lines 为全局升序 [[t,text],...]）。"""
        if self.cached and self._cached_result is not None:
            out = dict(self._cached_result)
            out['stats'] = dict(self.stats)
            out['segments'] = [self._seg_public(s) for s in self.segments]
            if not isinstance(out.get('llm_assist'), dict):
                out['llm_assist'] = self._llm_payload()
            out.setdefault('llm_used', bool((out.get('llm_assist') or {}).get('used')))
            out.setdefault('llm_segments_assisted', int((out.get('llm_assist') or {}).get('segments_assisted') or 0))
            out.setdefault('llm_model', str((out.get('llm_assist') or {}).get('model') or ''))
            out.setdefault('meta_songlist', list(self._meta_songlist or []))
            out.setdefault('llm_order', list(self._llm_order or []))
            out.setdefault('meta_songid', self._meta_songid_payload())
            return out
        done = self.done if final is None else bool(final)
        state = self.result_state()
        if not done:
            state = 'running'
        elif self.error:
            state = 'error'
        last_t = max((float(x[0]) for x in self.lines), default=0.0)
        match = str(self.item.get('title') or self.key or '')
        seg_done = [s for s in self.segments if s.get('kind') != 'intro']
        names = [s.get('lyric_name') or s.get('name_hint') or '' for s in seg_done]
        note = '动态分段拼接：%d 段，已出 %d 句' % (len(seg_done), len(self.lines))
        _clip_res = self._clip_result if isinstance(self._clip_result, dict) else None
        if _clip_res:
            note = str(_clip_res.get('align_note') or note)
        if (self.stats or {}).get('platform_sub_fallback'):
            note = '长混本地识别谐音错词较多，已改用与音频时间轴核验一致的 B 站原声字幕（%s）' % (
                (self.stats['platform_sub_fallback'] or {}).get('sub_match') or 'B站字幕')
        _ex_n = sum(1 for s in seg_done if s.get('sung_excerpt'))
        if _ex_n and _ex_n >= max(1, len(seg_done) // 2):
            note += '；按全片人声证据裁剪原词（只保留实唱句，已剔除未唱段落与名单）'
        elif self.tier != 'full':
            note += '；当前为%s' % TIER_LABELS.get(self.tier, self.tier)
        if self.timeline_suspect:
            note += '；部分片段为降级定位（时间轴仅供参考）'
        if self.error:
            note += '；错误：' + self.error[:60]
        out = {
            'long_mix_alg': MODULE_VERSION,
            'ok': not bool(self.error),
            'key': self.key,
            'source': 'long_mix',
            'source_name': '长视频动态拼接歌词',
            'match': match,
            'match_note': note,
            'align_note': note,
            'lines': [list(x) for x in self.lines],
            'line_count': len(self.lines),
            'has_time': True,
            'time_ok': True,
            'timeline_suspect': bool(self.timeline_suspect),
            'platform_sub_fallback': bool(self.stats.get('platform_sub_fallback')),
            'linewise_aligned': True,
            'manual_aligned': False,
            'long_mix': True,
            'long_mix_done': bool(done and not self.error),
            'long_mix_version': int(self.version),
            'long_mix_state': state,
            'long_mix_tier': self.tier,
            'long_mix_tier_label': TIER_LABELS.get(self.tier, self.tier),
            'long_mix_cached': bool(self.cached),
            'reused_from': self.stats.get('reused_from') or '',
            'long_mix_resumed': bool(self.resumed),
            'partial': not done,
            'updating': not done,
            'stable_until': round(float(self.stable_until), 2),
            'covered_to': self._display_ready_to(),
            'last_time': round(last_t, 2),
            'duration': round(self.dur, 2),
            'playlist_mode': self.playlist_mode,
            'playlist_source': self.playlist_source,
            'song_names': [n for n in names if n],
            'segments': [self._seg_public(s) for s in self.segments],
            'degraded_reasons': list(self.degraded_reasons),
            'tier_history': list(self.tier_history),
            'stats': dict(self.stats),
            'llm_assist': self._llm_payload(),
            'llm_used': bool(self._llm_assist_ok > 0),
            'llm_segments_assisted': int(self._llm_assist_ok or 0),
            'llm_model': str((getattr(self, '_llm_last', None) or {}).get('model') or ''),
            # W53：简介/评论区歌名 → LLM 分析 + ASR 多证据（歌单顺序/时间轴）结果
            'meta_songlist': [dict(x) for x in (self._meta_songlist or [])],
            'llm_order': list(self._llm_order or []),
            'meta_songid': self._meta_songid_payload(),
            'ts': round(self._now(), 3),
        }
        if _clip_res:
            out['long_mix_alg'] = 'longmix-1.3-clipmashup'
            out['source_name'] = '剪辑串烧·多歌混剪工作流'
            out['medley_workflow'] = 'clip_medley'
            out['clip_medley'] = True
            out['clip_evidence_source'] = str(_clip_res.get('evidence_source') or '')
            out['clip_candidates'] = int(_clip_res.get('candidates') or 0)
            out['clip_mashup_stats'] = dict(_clip_res.get('mashup_stats') or {})
        else:
            out['medley_workflow'] = 'full_medley'
        out['lyric_mode'] = self._lyric_mode()   # W91：当前歌词取舍模式（excerpt 默认 / full = 旧版整首原词按段铺）
        if self.error:
            out['error'] = self.error
        return out

    def snapshot(self):
        res = self.get_result()
        pct = 100.0 if self.done else (min(100.0, self._display_ready_to() / self.dur * 100.0) if self.dur > 0 else 0.0)
        return {
            'ok': not bool(self.error),
            'key': self.key,
            'running': not self.done,
            'done': bool(self.done),
            'finalized': bool(self._finished or self.cached),
            'error': self.error,
            'state': res['long_mix_state'],
            'stage': self._stage_text(),
            'pct': round(pct, 1),
            'version': int(self.version),
            'tier': self.tier,
            'tier_label': TIER_LABELS.get(self.tier, self.tier),
            'cached': bool(self.cached),
            'resumed': bool(self.resumed),
            'partial': not self.done,
            'updating': not self.done,
            'lines_count': len(self.lines),
            'covered_to': self._display_ready_to(),
            'stable_until': round(float(self.stable_until), 2),
            'duration': round(self.dur, 2),
            'playhead': round(self.playhead, 2),
            'segments': [self._seg_public(s) for s in self.segments],
            'degraded_reasons': list(self.degraded_reasons),
            'tier_history': list(self.tier_history),
            'stats': dict(self.stats),
            'result': res,
        }

    def get_status(self):
        return self.snapshot()

    def _seg_export(self, s):
        d = dict(s)
        d.pop('identified', None)
        if isinstance(d.get('cand_lines'), list) and len(d['cand_lines']) > 300:
            d['cand_lines'] = d['cand_lines'][:300]
        return d

    def export_state(self):
        with self._lock:
            return {
                'v': MODULE_VERSION, 'key': self.key, 'dur': round(self.dur, 2),
                'version': int(self.version), 'lines': [list(x) for x in self.lines],
                'stable_until': round(float(self.stable_until), 2),
                'segments': [self._seg_export(s) for s in self.segments],
                'sid_seq': int(self._sid_seq),
                'asr_ranges': [list(x) for x in self.asr_ranges],
                'asr_dead_ranges': [list(x) for x in self.asr_dead_ranges],
                'asr_lines': [list(x) for x in self.asr_lines][-4000:],
                'asr_lang': self.asr_lang,
                'names': list(self.names), 'name_cursor': int(self.name_cursor),
                'playlist_mode': self.playlist_mode, 'playlist_source': self.playlist_source,
                'timed_fixed': bool(self.timed_fixed), 'no_auto_segments': bool(self.no_auto_segments),
                'survival_inited': bool(self.survival_inited), 'emergency': bool(self.emergency),
                'tier': self.tier, 'tier_history': list(self.tier_history),
                'degraded_reasons': list(self.degraded_reasons),
                'timeline_suspect': bool(self.timeline_suspect),
                'done': bool(self.done), 'cached': bool(self.cached),
                'est_rtf': self.est_rtf, 'est_seg_overhead': self.est_seg_overhead,
                'stats': dict(self.stats), 'playhead': round(self.playhead, 2),
                'done_at_wall': round(self._now() - self.started_at, 3),
            }

    def import_state(self, state):
        with self._lock:
            if not isinstance(state, dict) or state.get('v') != MODULE_VERSION:
                return False
            if str(state.get('key') or '') != self.key:
                return False
            if self.dur > 0 and state.get('dur') and abs(_fnum(state.get('dur'), 0.0) - self.dur) > 2.5:
                return False
            # W24 通用防陈旧断点：固定时间轴歌单模式下，若当前解析出的曲目/区间签名与检查点不一致
            # （例如旧检查点 name_hint 只有歌手没有歌名、或评论时间轴已修正/更新），拒绝恢复旧断点，按新目录重算。
            if self.timed_fixed and self.playlist_mode == 'timed':
                fresh_sig = self._fresh_timed_signature()
                st_sig = [(round(_fnum(s.get('start'), 0.0), 1), str(s.get('name_hint') or '').strip())
                          for s in (state.get('segments') or [])
                          if isinstance(s, dict) and s.get('kind', 'song') == 'song']
                if fresh_sig and st_sig and fresh_sig != st_sig:
                    return False
            try:
                self.version = int(state.get('version') or 0)
                self.lines = [[round(_fnum(x[0], 0.0), 2), str(x[1])] for x in (state.get('lines') or [])
                              if isinstance(x, (list, tuple)) and len(x) >= 2 and str(x[1])]
                self._times = [float(x[0]) for x in self.lines]
                self._published_lines = [list(x) for x in self.lines]
                self.stable_until = _fnum(state.get('stable_until'), 0.0)
                self._published_stable = self.stable_until
                self.segments = []
                for s in (state.get('segments') or []):
                    if not isinstance(s, dict):
                        continue
                    d = dict(s)
                    d.setdefault('status', 'pending')
                    d.setdefault('finalized', False)
                    d.setdefault('lines', [])
                    d.setdefault('updates', 0)
                    d.setdefault('kind', 'song')
                    d.setdefault('cand_lines', None)
                    self.segments.append(d)
                self._reindex_segments()
                self._sid_seq = max(int(state.get('sid_seq') or 1), 1)
                for s in self.segments:
                    try:
                        n = int(str(s.get('sid') or 's0').lstrip('s'))
                        self._sid_seq = max(self._sid_seq, n + 1)
                    except Exception:
                        pass
                self.asr_ranges = self._merge_ranges(state.get('asr_ranges') or [])
                self.asr_dead_ranges = self._merge_ranges(state.get('asr_dead_ranges') or [])
                self.asr_lines = [list(x) for x in (state.get('asr_lines') or [])
                                  if isinstance(x, (list, tuple)) and len(x) >= 2]
                self.asr_lines.sort(key=lambda r: (_fnum(r[0], 0.0), str(r[1])))
                self.asr_lang = str(state.get('asr_lang') or '')
                self.name_cursor = int(state.get('name_cursor') or 0)
                if state.get('names'):
                    self.names = list(state.get('names') or [])
                self.playlist_mode = str(state.get('playlist_mode') or self.playlist_mode)
                self.playlist_source = str(state.get('playlist_source') or self.playlist_source)
                self.timed_fixed = bool(state.get('timed_fixed'))
                self.no_auto_segments = bool(state.get('no_auto_segments'))
                self.survival_inited = bool(state.get('survival_inited'))
                self.emergency = bool(state.get('emergency'))
                t = state.get('tier')
                if t in TIERS and _tier_index(t) <= _tier_index(self.tier):
                    self.tier = t
                self.tier_history = list(state.get('tier_history') or [])
                self.degraded_reasons = list(state.get('degraded_reasons') or [])
                self.timeline_suspect = bool(state.get('timeline_suspect'))
                self.done = bool(state.get('done'))
                self.cached = bool(state.get('cached'))
                self.est_rtf = max(0.01, _fnum(state.get('est_rtf'), self.est_rtf))
                self.est_seg_overhead = max(0.05, _fnum(state.get('est_seg_overhead'), self.est_seg_overhead))
                if isinstance(state.get('stats'), dict):
                    for k, v in state['stats'].items():
                        self.stats[k] = v
                self._archived = bool(self.done)
                if self.done:
                    self.done_at = self.started_at + _fnum(state.get('done_at_wall'), 0.0)
                if _fnum(state.get('playhead'), 0.0) > 0:
                    self.playhead = min(self.dur, _fnum(state.get('playhead'), 0.0))
            except Exception:
                return False
            return True


# ============================================================================
# 六、线程 runner / 单例注册表 / 便捷驱动
# ============================================================================
def _ex_norm_txt(s):
    t = str(s or '')
    try:
        import lyrics as _lyr_simp
        t = _lyr_simp._to_simp(t)
    except Exception:
        pass
    return ''.join(ch.lower() for ch in t if ch.isalnum())


def _ex_clean_txt(s):
    t = str(s or '').replace('\xa0', ' ').strip()
    return re.sub(r'\s{2,}', ' ', t)


def _align_evidence_stream(ev_sub, et_sub, ref_str, line_spans):
    """对齐单个子证据字符流与整首 LRC 字符流：只取同一连续匹配块重叠产生的锚点，不跨块拼单字。"""
    ev_s = ''.join(ev_sub)
    if not ev_s or not ref_str:
        return []
    import difflib as _df
    sm = _df.SequenceMatcher(None, ev_s, ref_str, autojunk=False)
    blocks = [b for b in sm.get_matching_blocks() if b.size >= 2]
    hits = []
    for info in line_spans:
        c0, c1, L = info['c0'], info['c1'], info['L']
        if L < 4:
            continue
        cands_blk = []
        for b in blocks:
            rs = max(c0, b.b)
            re_ = min(c1, b.b + b.size)
            ov = re_ - rs
            if ov < 2:
                continue
            et0 = et_sub[b.a + (rs - b.b)]
            et1 = et_sub[b.a + (re_ - 1 - b.b)]
            k0 = rs - c0
            if ov >= 3:
                slope = max(0.15, min(0.68, (et1 - et0) / float(max(1, ov - 1))))
            else:
                slope = 0.30
            cands_blk.append((et0 - k0 * slope, ov, slope))
        if not cands_blk:
            continue
        cands_blk.sort(key=lambda c: c[0])
        clusters = []
        for c in cands_blk:
            if clusters and c[0] - clusters[-1][-1][0] <= 2.2:
                clusters[-1].append(c)
            else:
                clusters.append([c])
        best_cl = max(clusters, key=lambda cl: (max(x[1] for x in cl), sum(x[1] for x in cl)))
        max_ov = max(x[1] for x in best_cl)
        sum_ov = sum(x[1] for x in best_cl)
        if not ((max_ov >= 3 and max_ov >= L * 0.25) or sum_ov >= max(4, L * 0.42)):
            continue
        w_sum = float(sum(x[1] for x in best_cl))
        t_start = sum(x[0] * x[1] for x in best_cl) / w_sum
        conf = min(1.0, max(max_ov / float(L), sum_ov / float(L) * 0.9))
        hits.append({'ci': info['ci'], 'txt': info['txt'], 't': round(t_start, 2),
                     'conf': round(conf, 3), 'n_cont': max_ov})
    return hits


# ===== W54：excerpt v2 —— 拼音读音 DP 对齐（补齐字符流匹配因 ASR 谐音错字漏掉的「真唱行」） =====
_EX_PHON_CACHE = {}


def _ex_v2_enabled():
    try:
        return str(os.environ.get('BM_LONG_MIX_EXCERPT_V2', '1') or '1').strip().lower() not in ('0', 'false', 'no', 'off')
    except Exception:
        return True


def _ex_phon_key(txt):
    tx = str(txt or '').strip()
    if tx in _EX_PHON_CACHE:
        return _EX_PHON_CACHE[tx]
    k = ''
    try:
        if re.search(r'[\u4e00-\u9fff]', tx):
            try:
                from pypinyin import lazy_pinyin, Style
                k = ''.join(x for x in lazy_pinyin(tx, style=Style.NORMAL, errors='ignore') if x and x.isalnum())
            except Exception:
                k = _ex_norm_txt(tx)
        else:
            k = re.sub(r'[\s\W_]+', '', tx.lower())
    except Exception:
        k = _ex_norm_txt(tx)
    if len(_EX_PHON_CACHE) > 40000:
        _EX_PHON_CACHE.clear()
    _EX_PHON_CACHE[tx] = k
    return k


def _ex_phon_sim(a, b):
    ka, kb = _ex_phon_key(a), _ex_phon_key(b)
    if not ka or not kb:
        return 0.0
    if ka == kb:
        return 1.0
    if len(ka) < 2 or len(kb) < 2:
        return 1.0 if (ka in kb or kb in ka) else 0.0
    sa = {ka[i:i + 2] for i in range(len(ka) - 1)}
    sb = {kb[i:i + 2] for i in range(len(kb) - 1)}
    return 2.0 * len(sa & sb) / max(1, len(sa) + len(sb))


def _ex_phon_align(cand, ev, thr=0.45):
    """单调 DP 对齐候选歌词行 -> 本段人声证据行；返回 [(ci, ei, sim)]。纯 CPU 轻量。"""
    G, A = len(cand), len(ev)
    if not G or not A:
        return []
    S = [[_ex_phon_sim(cand[i][1], ev[j][2]) for j in range(A)] for i in range(G)]
    dp = [[0.0] * (A + 1) for _ in range(G + 1)]
    bk = [[0] * (A + 1) for _ in range(G + 1)]
    for i in range(1, G + 1):
        Si = S[i - 1]
        dpi = dp[i]
        dpim = dp[i - 1]
        bki = bk[i]
        for j in range(1, A + 1):
            best = dpim[j]
            op = 1
            if dpi[j - 1] > best:
                best = dpi[j - 1]
                op = 2
            s = Si[j - 1]
            if s >= thr and dpim[j - 1] + s > best:
                best = dpim[j - 1] + s
                op = 3
            dpi[j] = best
            bki[j] = op
    i, j = G, A
    pairs = []
    while i > 0 and j > 0:
        op = bk[i][j]
        if op == 3:
            pairs.append((i - 1, j - 1, round(S[i - 1][j - 1], 3)))
            i -= 1
            j -= 1
        elif op == 1:
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    return pairs


def align_sung_excerpt(cand_lines, ev_lines, seg_start, seg_end):
    """从参考 LRC 中只截取「在本段人声证据里真唱过」的句子并锚定到真实人声时间。

    纯程序、零 GPU、零新增定时器：
    - 参考文本只保留非名单有效行（>=4 归一化字符），证据字符时间由各行 [t0,t1] 线性展开；
    - 按自然停顿/34s 窗切小唱段分别做字符流匹配（允许 DJ 串烧回跳副歌，块间互不抢占）；
    - 句首时间由各 LRC 句对应的真实连续字符块位置反推；仅在同序相邻锚点间补 <=2 句时间跨度吻合的漏检行；
    - 绝不在首尾外推、绝不把整首 LRC 平移或按比例铺满段窗、绝不把 ASR 错字当原词插入。
    """
    cand = []
    for t, txt in (cand_lines or []):
        tx = _ex_clean_txt(txt)
        if tx and not _is_credit_line_enh(tx) and _valid_lyric_text(tx) and len(_ex_norm_txt(tx)) >= 4:
            cand.append((float(t), tx))
    ev = []
    for x in (ev_lines or []):
        t0 = _line_t(x)
        t1 = _line_given_end(x)
        if t1 <= t0 + 0.05:
            t1 = t0 + _est_line_dur(_line_text(x))
        tx = _ex_clean_txt(_line_text(x))
        if not tx or t1 < seg_start - 1.5 or t0 > seg_end + 1.5:
            continue
        ev.append((float(t0), max(float(t0) + 0.4, float(t1)), tx))
    ev.sort(key=lambda r: r[0])
    ev_valid = sum(1 for t0, t1, tx in ev if len(_ex_norm_txt(tx)) >= 3 and not _is_credit_line_enh(tx))
    out = {'lines': [], 'matched': 0, 'ev_valid': ev_valid, 'out_count': 0, 'cov_t': 0.0, 'conf': 0.0, 'score': -1e9}
    if not cand or not ev:
        return out

    ref_chars = []
    line_spans = []
    for ci, (t, tx) in enumerate(cand):
        ns = _ex_norm_txt(tx)
        c0 = len(ref_chars)
        ref_chars.extend(ns)
        line_spans.append({'ci': ci, 't': t, 'txt': tx, 'c0': c0, 'c1': len(ref_chars), 'L': len(ns)})
    ref_str = ''.join(ref_chars)

    ev_chars, et = [], []
    for t0, t1, tx in ev:
        ns = _ex_norm_txt(tx)
        if not ns:
            continue
        dur = max(0.4, t1 - t0)
        usable = max(0.3, dur - min(0.3, dur * 0.1))
        for k, ch in enumerate(ns):
            ev_chars.append(ch)
            et.append(t0 + (k / float(max(1, len(ns)))) * usable)
    ev_str = ''.join(ev_chars)
    if not ref_str or not ev_str:
        return out

    passages, cur = [], []
    for i in range(len(ev_str)):
        if cur:
            gap = et[i] - et[i - 1]
            if (gap > 1.7 and len(cur) >= 18) or (et[i] - et[cur[0]]) > 34.0:
                passages.append(cur)
                cur = []
        cur.append(i)
    if cur:
        passages.append(cur)

    all_hits = []
    for p in passages:
        all_hits.extend(_align_evidence_stream([ev_str[i] for i in p], [et[i] for i in p], ref_str, line_spans))
    all_hits.sort(key=lambda h: (h['t'], -h['conf']))
    merged = []
    for h in all_hits:
        dup = None
        for m in merged:
            if m['ci'] == h['ci'] and abs(m['t'] - h['t']) < 4.0:
                dup = m
                break
        if dup is None:
            merged.append(h)
        elif (h['n_cont'], h['conf']) > (dup['n_cont'], dup['conf']):
            dup.update(h)
    merged = sorted([h for h in merged if seg_start - 1.0 <= h['t'] <= seg_end + 0.8], key=lambda h: h['t'])
    rows = []
    for h in merged:
        if rows and h['t'] - rows[-1]['t'] < 1.15:
            if h['conf'] > rows[-1]['conf'] + 0.12:
                rows[-1] = h
            continue
        rows.append(h)

    # W54 excerpt v2：字符流漏检的「真唱行」用拼音读音 DP 对齐补齐（已字符命中行保持原高置信时间）
    if _ex_v2_enabled() and rows is not None:
        try:
            ph_pairs = _ex_phon_align(cand, ev, thr=0.45)
            if ph_pairs:
                char_ci = {r['ci']: r for r in rows}
                add_rows = []
                for ci, ei, sm in ph_pairs:
                    if ci in char_ci:
                        continue
                    tx = cand[ci][1]
                    if not tx or _is_credit_line_enh(tx):
                        continue
                    add_rows.append({'ci': ci, 'txt': tx, 't': round(float(ev[ei][0]), 2),
                                     'conf': round(max(0.25, min(0.85, float(sm) * 0.7)), 3), 'n_cont': 0})
                if add_rows:
                    rows_all = rows + add_rows
                    rows_all.sort(key=lambda h: (h['t'], -h['conf']))
                    rows2 = []
                    for h in rows_all:
                        if rows2 and h['t'] - rows2[-1]['t'] < 1.15:
                            if h['conf'] > rows2[-1]['conf'] + 0.12 and h['ci'] != rows2[-1].get('ci'):
                                rows2[-1] = h
                            continue
                        rows2.append(h)
                    rows = rows2
        except Exception:
            pass

    extra = []
    for k in range(len(rows) - 1):
        r0, r1 = rows[k], rows[k + 1]
        ci0, ci1 = r0['ci'], r1['ci']
        dc = ci1 - ci0 - 1
        dt = r1['t'] - r0['t']
        if 1 <= dc <= 6 and 2.0 < dt <= 120.0:
            lt0, lt1 = cand[ci0][0], cand[ci1][0]
            if lt1 > lt0:
                lrc_dt = lt1 - lt0
                if 0.25 <= lrc_dt / dt <= 3.5:
                    for cc in range(ci0 + 1, ci1):
                        frac = max(0.15, min(0.85, (cand[cc][0] - lt0) / lrc_dt))
                        ti = r0['t'] + frac * dt
                        if not any(abs(ti - r['t']) < 1.6 for r in rows):
                            extra.append({'t': round(ti, 2), 'txt': cand[cc][1], 'conf': 0.2})
    final_lines = []
    for r in sorted(rows + extra, key=lambda r: r['t']):
        if final_lines and r['t'] - final_lines[-1][0] < 1.1:
            continue
        if seg_start - 0.8 <= r['t'] <= seg_end + 0.8:
            final_lines.append([round(r['t'], 2), r['txt']])

    ev_span = max(1.0, ev[-1][0] - ev[0][0]) if ev else 1.0
    out_span = (final_lines[-1][0] - final_lines[0][0]) if len(final_lines) >= 2 else 0.0
    span_ratio = min(1.0, max(0.0, out_span / ev_span))
    mean_conf = sum(r['conf'] for r in rows) / float(max(1, len(rows)))
    covered_ev = 0
    for t0, t1, tx in ev:
        if len(_ex_norm_txt(tx)) < 3 or _is_credit_line_enh(tx):
            continue
        if any(t0 - 3.5 <= l[0] <= t1 + 1.5 for l in final_lines):
            covered_ev += 1
    ev_line_cov = covered_ev / float(max(1, ev_valid))
    short_frac = sum(1 for l in final_lines if len(_ex_norm_txt(l[1])) <= 5) / float(max(1, len(final_lines)))
    # W54：证据覆盖率相同时优先「解释更多真唱行」的完整候选（避免短候选/截断候选抢分导致漏句）
    match_ratio = min(1.0, len(rows) / float(max(1, ev_valid)))
    score = ev_line_cov * 30.0 + match_ratio * 12.0 + span_ratio * 8.0 + mean_conf * 10.0 - short_frac * 6.0
    out.update({'lines': final_lines, 'matched': len(rows), 'out_count': len(final_lines),
                'cov_t': round(ev_line_cov, 3), 'conf': round(mean_conf, 3), 'score': round(score, 3)})
    return out


def pick_sung_excerpt_from_candidates(cands, ev_lines, seg_start, seg_end, hint=''):
    """在候选 LRC 池里用本段人声证据选出最匹配的一版（自动纠正错别字歌名/选错版本）。"""
    best_c, best_fit, best_total = None, None, -1e9
    try:
        import lyrics as _lyr_sc
        _name_sc = _lyr_sc._name_score
    except Exception:
        _name_sc = None
    for c in (cands or []):
        ls = (c or {}).get('lines') if isinstance(c, dict) else None
        if not ls:
            continue
        r = align_sung_excerpt(ls, ev_lines, seg_start, seg_end)
        ns = 50.0
        if _name_sc and hint:
            try:
                ns = _name_sc(str(c.get('title') or ''), [hint], cand=hint)
            except Exception:
                ns = 50.0
        tot = r['score'] + min(2.0, max(0.0, float(ns) / 50.0))
        if tot > best_total:
            best_total, best_c, best_fit = tot, c, r
    return best_c, best_fit


class LongMixRunner:
    """后台线程驱动 LongMixScheduler.tick() 的轻量包装（每个视频 key 单实例）。"""

    def __init__(self, item, deps=None, config=None, force=False):
        self.scheduler = LongMixScheduler(item, deps=deps, config=config, force=force, defer_init=True)
        self.key = self.scheduler.key
        self._stop = threading.Event()
        self.thread = None
        self.error = ''
        self._ctx = None

    @property
    def done(self):
        return bool(self.scheduler.done)

    def start(self):
        t = threading.Thread(target=self._loop, daemon=True, name='long-mix-' + (self.key or 'x')[:12])
        self.thread = t
        t.start()
        return t

    def _loop(self):
        interval = float(self.scheduler.cfg.get('runner_interval_sec') or 0.012)
        try:
            import lyric_task_manager as _tm_lm
            self._ctx = _tm_lm.begin(self.key, kind='long_mix', register=True, force_refresh=False)
            self.scheduler._abort_cb = lambda: (self._stop.is_set() or (self._ctx is not None and self._ctx.is_cancelled()))
            with self._ctx.use():
                while not self._stop.is_set() and not self.scheduler.done and not self._ctx.is_cancelled():
                    self.scheduler.tick()
                    if self.scheduler.done:
                        break
                    self._stop.wait(interval)
        except Exception as e:
            self.error = str(e)[:160]
        finally:
            if self._ctx is not None:
                try:
                    import lyric_task_manager as _tm_lf
                    _tm_lf.finish_task(self._ctx)
                except Exception:
                    pass

    def stop(self, join_timeout=1.0):
        self._stop.set()
        if self._ctx is not None:
            try:
                self._ctx.cancel('long_mix_stop')
            except Exception:
                pass
        t = self.thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            try:
                t.join(join_timeout)
            except Exception:
                pass

    def snapshot(self):
        st = self.scheduler.snapshot()
        st['runner_alive'] = bool(self.thread is not None and self.thread.is_alive())
        if self.error:
            st['runner_error'] = self.error
        return st


_RUNNERS = {}
_REG_LOCK = threading.RLock()


def start_long_mix(item, deps=None, config=None, force=False, background=True):
    """启动（或复用进行中）长混剪动态拼接任务。

    返回快照 dict（含 started / already_running / result 等字段），立即返回不阻塞请求：
    - background=True：起后台线程逐 tick 推进；
    - background=False：仅创建调度器不驱动（由调用方自行 tick，如接入 smart_lyric 现有任务线程）。
    """
    key = _item_key(item)
    if not key:
        return {'ok': False, 'error': '缺少视频 key', 'key': '', 'started': False, 'already_running': False}
    with _REG_LOCK:
        cur = _RUNNERS.get(key)
        if cur is not None and not cur.done and not force:
            st = cur.snapshot()
            st['started'] = False
            st['already_running'] = True
            return st
        if cur is not None:
            cur.stop(0.3)
        runner = LongMixRunner(item, deps=deps, config=config, force=force)
        _RUNNERS[key] = runner
    if background:
        runner.start()
    st = runner.snapshot()
    st['started'] = True
    st['already_running'] = False
    return st


def get_long_mix_status(key):
    """查询某视频的动态拼接进度/部分结果（供接口轮询）。"""
    key = str(key or '')
    with _REG_LOCK:
        r = _RUNNERS.get(key)
        if r is None:
            return {'ok': True, 'key': key, 'running': False, 'done': False, 'state': 'idle', 'pct': 0,
                    'version': 0, 'lines_count': 0, 'partial': False, 'updating': False,
                    'segments': [], 'result': None, 'error': ''}
        st = r.snapshot()
        st['runner_alive'] = bool(r.thread is not None and r.thread.is_alive())
        if r.error:
            st['runner_error'] = r.error
        return st


def stop_long_mix(key, join_timeout=1.0):
    with _REG_LOCK:
        r = _RUNNERS.get(str(key or ''))
    if r is None:
        return {'ok': True, 'stopped': False, 'key': str(key or '')}
    r.stop(join_timeout)
    return {'ok': True, 'stopped': True, 'key': str(key or '')}


def cancel_tasks(keys=None, exclude_keys=None, reason='manual_cancel'):
    """统一取消钩子：停止匹配的 long_mix runner（含运行中与已完成注册表项的 ctx 取消），返回 cancelled_keys。"""
    ex = set(str(k) for k in (exclude_keys or ()) if k)
    with _REG_LOCK:
        if keys is None:
            targets = [k for k in _RUNNERS.keys() if k not in ex]
        else:
            tset = set(str(k) for k in (keys or ()) if k) - ex
            # 指定 keys 时也覆盖注册表里仍在跑的匹配项
            targets = sorted(set(k for k in _RUNNERS.keys() if k in tset) | (tset & set(_RUNNERS.keys())))
    cancelled, stopped = [], []
    for k in sorted(set(targets)):
        r = None
        with _REG_LOCK:
            r = _RUNNERS.get(k)
        if r is not None:
            r.stop(0.25)
            stopped.append(k)
        cancelled.append(k)
    return {'ok': True, 'cancelled_keys': cancelled, 'stopped': stopped, 'reason': str(reason or '')}


def long_mix_running(key=None):
    with _REG_LOCK:
        if key is None:
            return [k for k, r in _RUNNERS.items() if not r.done]
        r = _RUNNERS.get(str(key))
        return bool(r is not None and not r.done)


def clear_long_mix_registry():
    """测试/热重载用：清空注册表（不停止线程；正常业务无需调用）。"""
    with _REG_LOCK:
        _RUNNERS.clear()


def drive(scheduler, max_ticks=200000, stop_at_playback_end=False):
    """顺序驱动调度器直到完成（或播放到头/达到 tick 上限）。测试与同步调用用。"""
    n = 0
    while not scheduler.done and n < int(max_ticks):
        if stop_at_playback_end and scheduler.dur > 0 and scheduler.playhead >= scheduler.dur - 1e-6:
            break
        scheduler.tick()
        n += 1
    return scheduler.snapshot()


def run_sync(item, deps=None, config=None, force=False, max_ticks=200000, stop_at_playback_end=False):
    sched = LongMixScheduler(item, deps=deps, config=config, force=force)
    return drive(sched, max_ticks=max_ticks, stop_at_playback_end=stop_at_playback_end)


# ============================================================================
# 七、生产适配器（懒加载现有后端；离线测试不会走到这里）
# ============================================================================
def _prod_store_paths(key):
    try:
        import paths as _paths
        base = os.path.join(_paths.root_dir(), '.long_mix_state')
    except Exception:
        base = ''
    if not base:
        base = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.long_mix_state')
    return base


def _prod_safe_key(key):
    return re.sub(r'[^0-9A-Za-z_\-]', '_', str(key or 'x'))


def build_prod_deps(item=None, key=None, *, emit=None, archive_override=None, use_discover=True,
                    use_energy=False, allow_cpu_survival=True):
    """构造接入现有后端的依赖字典（全部懒加载 + 异常兜底）。

    注意：这里只定义「接线」，不改变现有行为；W9-D / 主代理下轮接入时可整体使用，也可只挑需要的键覆盖。
    """
    key = key or _item_key(item)
    deps = {}

    def _clock():
        return time.time()

    def _capability():
        cap = {'device': 'cpu', 'asr_available': True, 'asr_rtf': 0.0, 'tier_hint': None}
        try:
            import hw_policy as _hp
            fn = getattr(_hp, 'current_capability', None) or getattr(_hp, 'get_capability', None)
            if callable(fn):
                c = fn() or {}
                if isinstance(c, dict):
                    cap.update({k: c[k] for k in ('device', 'asr_available', 'asr_rtf', 'tier_hint') if k in c})
                    return cap
        except Exception:
            pass
        try:
            import hw_detect as _hd
            c = None
            fn = getattr(_hd, 'detect', None) or getattr(_hd, 'get_hw', None)
            if callable(fn):
                c = fn() or {}
            if isinstance(c, dict):
                has_cuda = bool(c.get('cuda') or c.get('nvidia') or c.get('gpu_vendor') == 'nvidia')
                cap['device'] = 'cuda' if has_cuda else ('igpu' if c.get('igpu') or c.get('integrated') else 'cpu')
        except Exception:
            pass
        if not allow_cpu_survival and cap.get('device') == 'cpu':
            cap['asr_available'] = False
        return cap

    def _discover(it):
        try:
            import compilation as _comp
            segs, mode, src = _comp._discover(it, '')
            if mode == 'timed' and segs:
                return {'mode': 'timed', 'timed': [[_fnum(t), n] for t, n in segs if t is not None],
                        'names': [], 'source_label': src}
            if segs:
                _names = [n for _t, n in segs if n and not _is_junk_track_name(n)]
                if len(_names) >= 2:
                    return {'mode': 'ordered', 'names': _names, 'timed': [], 'source_label': src}
        except Exception:
            pass
        # 标题歌单（过滤「开车/学习/洗澡」等用途标签伪歌名）
        names = [n for n in parse_title_tracklist((it or {}).get('title') or '') if not _is_junk_track_name(n)]
        if len(names) >= 2:
            return {'mode': 'ordered', 'names': names, 'timed': [], 'source_label': '标题歌单解析'}
        return {'mode': 'none', 'names': [], 'timed': [], 'source_label': ''}

    _EX_POOL_MEMO = {}

    def _ex_lrc_key(lines):
        import hashlib as _hl
        s = norm_text(''.join(str(t) for _, t in (lines or [])[:60]))
        return _hl.md5(s.encode('utf-8')).hexdigest()[:12]

    def _memo_fetch(pid, sn):
        cid = str(sn.get('id') or sn.get('hash') or sn.get('rid') or '')
        key = (pid, cid)
        if key in _EX_POOL_MEMO:
            return _EX_POOL_MEMO[key]
        try:
            import lyrics as _lm2
            lines = _lm2._cand_fetch(pid, sn)
        except Exception:
            lines = None
        if len(_EX_POOL_MEMO) < 400:
            _EX_POOL_MEMO[key] = lines
        return lines

    def _ex_fetch_pool_by_name(name, ns_min=20.0):
        import lyrics as _lyr_p
        qs = _lyr_p.extract_song_candidates(name) or [name]
        fq = re.sub(r'\s+', ' ', re.sub(r'【[^】]*】|\[[^\]]*\]', '', str(name or ''))).strip(' -_|')
        if fq and fq.lower() not in [x.lower() for x in qs]:
            qs.append(fq)
        parts = [p.strip() for p in re.split(r'\s+[-–—]\s+', str(name or '')) if p.strip()]
        if len(parts) >= 2:
            for x in (parts[-1], '%s %s' % (parts[-1], parts[0])):
                if x.lower() not in [y.lower() for y in qs]:
                    qs.insert(0, x)
        queries = [x for x in qs if len(norm_text(x)) >= 1][:4]
        import concurrent.futures as _cf
        jobs = []
        _plats = (('netease', 12), ('kugou', 10), ('kuwo', 6))

        def _search_plat(pl):
            pid, lim = pl
            try:
                pool = _lyr_p._cand_search_pool(pid, queries[:3]) or []
            except Exception:
                pool = []
            return pid, lim, pool

        # W110（P1-2）：三平台候选搜索并发执行（map 保持原平台顺序，后续排序/去重结果与串行完全一致）
        with _cf.ThreadPoolExecutor(max_workers=3) as _ex_s:
            _plat_results = list(_ex_s.map(_search_plat, _plats))
        for pid, lim, pool in _plat_results:
            def _sc(sn, _pid=pid):
                nm = str(sn.get('name') or sn.get('match_name') or '') if _pid == 'netease' else str(sn.get('match_name') or sn.get('filename') or '')
                ns = _lyr_p._name_score(nm, queries, cand=queries[0])
                cd = _lyr_p._cand_duration_sec(sn, _pid)
                return ns + (-15.0 if (cd and (cd < 55 or cd > 480)) else 0.0)

            for sn in sorted(pool[:36], key=_sc, reverse=True)[:lim]:
                nm = str(sn.get('name') or sn.get('match_name') or '')
                if _lyr_p._name_score(nm, queries, cand=queries[0]) >= ns_min:
                    jobs.append((pid, sn))
        seen, uj = set(), []
        for pid, sn in jobs:
            cid = str(sn.get('id') or sn.get('hash') or '')
            if (pid, cid) in seen:
                continue
            seen.add((pid, cid))
            uj.append((pid, sn))
        out = []
        import concurrent.futures as _cf
        with _cf.ThreadPoolExecutor(max_workers=8) as ex:
            futs = [(pid, sn, ex.submit(_memo_fetch, pid, sn)) for pid, sn in uj]
            for pid, sn, fu in futs:
                try:
                    lines = fu.result(timeout=14)
                except Exception:
                    lines = None
                if lines and len(lines) >= 4:
                    out.append({'title': _lyr_p._cand_title(sn, pid), 'pid': pid, 'lines': lines})
        return out

    def _ex_fetch_snippet_lrcs(seg_ev):
        import lyrics as _lyr_s
        texts = []
        for x in (seg_ev or []):
            tx = _ex_clean_txt(x[1])
            nt = norm_text(tx)
            if 5 <= len(nt) <= 13 and not _is_credit_line_enh(tx) and not re.search(r'[A-Za-z]{3}', tx):
                if tx not in texts:
                    texts.append(tx)
        if len(texts) > 5:
            idxs = sorted(set([0, len(texts) // 4, len(texts) // 2, 3 * len(texts) // 4, len(texts) - 1]))
            texts = [texts[i] for i in idxs]
        import concurrent.futures as _cf

        def _one(q):
            try:
                songs = _lyr_s.ne_search(q, limit=2, stype=1006) or []
            except Exception:
                return []
            got = []
            for s in songs[:2]:
                if not isinstance(s, dict) or not s.get('id'):
                    continue
                ck = ('ne_id', str(s['id']))
                if ck not in _EX_POOL_MEMO:
                    try:
                        raw = _lyr_s.parse_lrc(_lyr_s.ne_lyric(s.get('id')) or '')
                        _EX_POOL_MEMO[ck] = [[float(t), _ex_clean_txt(x)] for t, x in (raw or []) if _ex_clean_txt(x)]
                    except Exception:
                        _EX_POOL_MEMO[ck] = None
                clean = _EX_POOL_MEMO[ck]
                if clean and len(clean) >= 4:
                    ar = ''
                    if s.get('artists'):
                        ar = '/'.join(str(a.get('name') or '') for a in s['artists'] if isinstance(a, dict))
                    elif s.get('artist'):
                        ar = str(s['artist'])
                    got.append({'title': str(s.get('name') or '') + ((' - ' + ar) if ar else ''),
                                'pid': 'netease', 'lines': clean})
            return got

        out = []
        if texts:
            with _cf.ThreadPoolExecutor(max_workers=4) as ex:
                for lst in ex.map(_one, texts):
                    for c in lst:
                        out.append(c)
        return out

    def _whole_candidate(it):
        """W106：整条曲库同名候选（只读检索，不写缓存）。返回 {name,pid,lines,score} 或 None。"""
        try:
            title = str((it or {}).get('title') or '')
            dur = _fnum((it or {}).get('duration') or (it or {}).get('page_duration'), 0.0)
            if not title:
                return None
            import lyrics as _lyr_w
            qs = []
            for m in re.findall(r'《([^《》]{1,40})》', title):
                m = m.strip()
                if m and m not in qs:
                    qs.append(m)
            base = re.sub(r'[【\[（(][^】\]）)]{0,24}[】\]）)]', ' ', title)
            base = _clean_track_name(base)
            if base and base not in qs:
                qs.append(base)
            try:
                for x in (_lyr_w.extract_song_candidates(title) or []):
                    if x and x not in qs:
                        qs.append(x)
            except Exception:
                pass
            # W107 (_whole_query_w107)：补入生产单曲匹配同款标题查询（_queries_for 前 3 个，如「古风DJ大」），
            # 只做《》+extract_song_candidates 时把「古风DJ大串烧」查成同名无词条，会漏掉 56 行官方串烧词
            try:
                for x in ((_lyr_w._queries_for(it, '') or [])[:3]):
                    x = str(x or '').strip()
                    if x and x not in qs:
                        qs.append(x)
            except Exception:
                pass
            qs = [x for x in qs if 1 <= len(norm_text(x)) <= 40][:6]
            if not qs:
                return None
            tnorm = norm_text(title)
            pool = []
            import concurrent.futures as _cfw

            def _fetch_whole_q(q):
                try:
                    return _ex_fetch_pool_by_name(q, ns_min=10.0) or []
                except Exception:
                    return []

            # W110（P1-2）：多个标题查询词并发检索整条候选（map 保持原 qs 顺序，best 评分/平局优先次序完全不变）
            with _cfw.ThreadPoolExecutor(max_workers=3) as _exw:
                for q, got in zip(qs, _exw.map(_fetch_whole_q, qs)):
                    for c in got:
                        c2 = dict(c)
                        c2['_q'] = q
                        pool.append(c2)
            if not pool:
                return None
            best = None
            for c in pool:
                lines = c.get('lines') or []
                if len(lines) < 6:
                    continue
                ts = []
                for x in lines:
                    if isinstance(x, (list, tuple)) and len(x) >= 2:
                        try:
                            ts.append(float(x[0]))
                        except Exception:
                            pass
                if len(ts) < 6:
                    continue
                last = max(ts)
                if dur > 0 and not (0.70 <= last / dur <= 1.35):
                    continue
                ct = str(c.get('title') or '')
                ctn = norm_text(ct)
                hit_q = 0
                for q in qs:
                    a = norm_text(q)
                    # 同名强相关：查询词出现在视频标题里，且候选标题以该词为主体（包含或前缀）
                    if a and a in tnorm and len(a) >= 2 and (a in ctn):
                        hit_q = max(hit_q, len(a))
                if not hit_q:
                    continue
                pid = str(c.get('pid') or '')
                prio = 0.06 if pid == 'netease' else (0.04 if pid == 'kugou' else 0.0)
                fit = 0.05 if (dur > 0 and 0.85 <= last / dur <= 1.15) else 0.0
                qn = norm_text(c.get('_q') or '')
                excess = max(0, len(ctn) - len(qn))
                sc = hit_q * 0.02 + prio + fit - 0.003 * min(excess, 30)
                # 同名但不同版本（5.0/加长版/加速/降调/remix…）降权：优先与查询同版本词条
                if re.search(r'加长|延长|完整版|串烧\s*\d|\d+\.\d+版|\d+\.\d+[》\s]|remix|加速|降调|倍速', ct, re.I) \
                        and not re.search(r'\d', c.get('_q') or ''):
                    sc -= 0.03
                if best is None or sc > best['score']:
                    best = {'name': ct, 'pid': pid, 'lines': lines, 'score': round(sc, 3),
                            'cand_last': round(last, 2), 'q': str(c.get('_q') or '')}
            return best
        except Exception:
            return None

    def _excerpt_pool(it, name, seg_ev, dur_hint):
        import concurrent.futures as _cf2
        with _cf2.ThreadPoolExecutor(max_workers=2) as _ex2:
            _f1 = _ex2.submit(_ex_fetch_pool_by_name, name) if name else None
            _f2 = _ex2.submit(_ex_fetch_snippet_lrcs, seg_ev)
            name_cands = (_f1.result() if _f1 else []) or []
            snip_cands = (_f2.result() or []) if _f2 else []
        uniq, ordered = {}, []
        for c in (snip_cands + name_cands):
            hk = _ex_lrc_key(c['lines'])
            if hk in uniq:
                continue
            uniq[hk] = 1
            ordered.append(c)
        return ordered[:40]

    def _asr_read_cached(it):
        dur = _fnum((it or {}).get('page_duration') or (it or {}).get('duration'), 0.0)
        local = None
        try:
            import smart_lyric as _sm
            d = _sm.read_cached_asr(it, max_sec=0)
            if isinstance(d, dict) and d.get('lines'):
                cov = _fnum(d.get('covered_to'), 0.0)
                if cov <= 0:
                    cov = max(_fnum(x[0]) for x in d['lines'] if x) + 2.0
                local = {'lines': d.get('lines') or [], 'chars': d.get('chars') or [],
                         'covered_to': cov, 'lang': d.get('lang') or '', 'source': 'local_asr_cache'}
                if dur <= 0 or cov >= 0.85 * dur:
                    return local
        except Exception:
            local = None
        # B站平台 AI 字幕：1~2s 获取、覆盖全片真实人声时间轴，仅作「唱没唱/唱到哪句」的证据；
        # 最终文本仍由 align_sung_excerpt 从官方原词 LRC 中裁剪，不直接输出平台 AI 错字。
        try:
            import lyrics as _lyr_bili
            _sub = _lyr_bili._fetch_bili_subtitle(it, 'orig')
            _lines = (_sub or {}).get('lines') if isinstance(_sub, dict) else None
            if isinstance(_lines, list) and len(_lines) >= 6:
                _norm = []
                _maxe = 0.0
                for _x in _lines:
                    if isinstance(_x, (list, tuple)) and len(_x) >= 2:
                        _t0 = _fnum(_x[0], -1.0)
                        if _t0 < 0:
                            continue
                        _te = _fnum(_x[2], 0.0) if len(_x) >= 3 else (_t0 + _est_line_dur(str(_x[1])))
                        if _te <= _t0:
                            _te = _t0 + _est_line_dur(str(_x[1]))
                        _norm.append([round(_t0, 2), _ex_clean_txt(_x[1]), round(_te, 2)])
                        if _te > _maxe:
                            _maxe = _te
                if len(_norm) >= 6:
                    _cov = min(dur, max(_maxe + 6.0, _maxe)) if dur > 0 else _maxe
                    return {'lines': _norm, 'chars': [], 'covered_to': _cov,
                            'lang': str((_sub or {}).get('lan_doc') or (_sub or {}).get('lan') or 'zh'),
                            'source': 'bili_ai_sub_asr'}
        except Exception:
            pass
        # W86 多语言/无字幕兜底：复用既有全片 ASR（smart_lyric.run_asr_full，唯一 GPU 槽位 + 分段缓存）。
        # 仅当无平台字幕、且本地无全片缓存时触发一次；结果落原生 ASR 缓存，之后零开销复用。不新增守护/定时器。
        try:
            import smart_lyric as _sm2
            try:
                import media_tier_policy as _mtp
                _bdg = _mtp.get_budget() or 'auto'
            except Exception:
                _bdg = 'auto'
            try:
                import lyric_task_manager as _tm_ab
                _k = _item_key(it)
                _ab = (lambda: _tm_ab.is_current_thread_cancelled(_k))
            except Exception:
                _ab = None
            _res = None
            try:
                _res = _sm2.run_asr_full(it, lang=None, max_sec=0, budget=_bdg, manual_fast=False,
                                         force=False, should_abort=_ab)
            except TypeError:
                _res = _sm2.run_asr_full(it, lang=None, max_sec=0, budget=_bdg, manual_fast=False, force=False)
            if isinstance(_res, dict) and _res.get('lines') and len(_res.get('lines') or []) >= 2:
                _cov2 = _fnum(_res.get('covered_to'), 0.0)
                if _cov2 <= 0:
                    _cov2 = min(dur, max(_fnum(x[0]) for x in _res['lines'] if x) + 2.0) if dur > 0 else (
                        max(_fnum(x[0]) for x in _res['lines'] if x) + 2.0)
                return {'lines': _res.get('lines') or [], 'chars': _res.get('chars') or [],
                        'covered_to': _cov2, 'lang': _res.get('lang') or '', 'source': 'local_asr_full'}
            if local and local.get('lines'):
                return local
        except Exception:
            if local and local.get('lines'):
                return local
        return local if (local and local.get('lines')) else None

    def _asr_transcribe(it, start, end, tier):
        """分段 ASR：优先复用 smart_lyric 的分段缓存/唯一 GPU 槽位，串行识别 [start,end)。"""
        try:
            import smart_lyric as _sm
            import lyrics as _lyr
            k = _item_key(it)
            # 1) 已有缓存先切一段
            cur = _sm.read_cached_asr(it, max_sec=end)
            if isinstance(cur, dict) and cur.get('lines'):
                seg_lines = [list(x) for x in cur['lines'] if start - 0.5 <= _fnum(x[0], -1) <= end + 0.5]
                cov = _fnum(cur.get('covered_to'), 0.0)
                if seg_lines and cov >= end - 1.5:
                    return {'ok': True, 'lines': seg_lines, 'chars': [], 'lang': cur.get('lang') or '', 'from_cache': True}
            # 2) 调 run_asr_full 续跑（内部走 smart 分段缓存 + gpu_slot 串行槽位；绑定本任务取消回调）
            budget = 'fast' if tier == 'survival' else 'balanced'
            _ab_fn = None
            try:
                import lyric_task_manager as _tm_ab_lm
                _ab_fn = lambda: _tm_ab_lm.is_current_thread_cancelled(k)
            except Exception:
                pass
            try:
                res = _sm.run_asr_full(it, lang=None, max_sec=end, budget=budget, manual_fast=False,
                                       force=False, should_abort=_ab_fn)
                # W79-Iter2：B站 playurl 偶发 412/瞬断时退避重试一次，避免整段 survival 探测全败
                if (not isinstance(res, dict) or not res.get('lines')) and not (
                        callable(_ab_fn) and _ab_fn()):
                    err0 = str((res or {}).get('error') or '')
                    if any(k in err0 for k in ('音频', '412', 'playurl', '切片', '无结果', '识别')):
                        import time as _t_retry
                        _t_retry.sleep(1.5)
                        res = _sm.run_asr_full(it, lang=None, max_sec=end, budget=budget, manual_fast=False,
                                               force=False, should_abort=_ab_fn)
            except getattr(_sm, '_Preempted', Exception):
                return {'ok': False, 'cancelled': True, 'error': '长混剪分段识别已取消/让位', 'lines': []}
            if isinstance(res, dict) and res.get('cancelled'):
                return {'ok': False, 'cancelled': True, 'lines': []}
            if isinstance(res, dict) and res.get('lines'):
                lines = [list(x) for x in res['lines'] if start - 0.5 <= _fnum(x[0], -1) <= end + 0.5]
                if lines:
                    return {'ok': True, 'lines': lines, 'chars': res.get('chars') or [],
                            'lang': res.get('lang') or '', 'from_cache': bool(res.get('from_cache'))}
            # 3) 尝试 smart 分段识别单段
            try:
                seg = _sm._segment_asr_once(it, start, max(20.0, end - start))
                if isinstance(seg, dict) and seg.get('ok'):
                    return {'ok': True, 'lines': seg.get('lines') or [], 'chars': seg.get('chars') or [],
                            'lang': seg.get('lang') or ''}
            except Exception:
                pass
            return {'ok': False, 'error': '分段识别无结果', 'lines': []}
        except Exception as e:
            return {'ok': False, 'error': str(e)[:100], 'lines': []}

    def _identify(it, seg_meta, asr_lines, tier, hint, candidates):
        """识曲：先用 ASR 歌词片段搜原曲（smart_lyric 现有搜索能力），再退回候选歌单名。"""
        try:
            import smart_lyric as _sm
            clean = [[x[0], x[1]] for x in (asr_lines or []) if _valid_lyric_text(_line_text(x))]
            # 1) 片段搜原词
            if clean and len(clean) >= 2:
                try:
                    snips = _sm._pick_asr_snippets(clean, 2, window_sec=40.0)
                except Exception:
                    snips = [clean[i][1] for i in range(min(3, len(clean)))]
                try:
                    cands = _sm._search_lrc_by_snippets(clean, max_snippets=2, per_snip=3, timeout_budget=6.0) or []
                except Exception:
                    cands = []
                best = None
                for c in cands:
                    if not isinstance(c, dict):
                        continue
                    sc = _fnum(c.get('score'), 0.0)
                    if best is None or sc > best[0]:
                        best = (sc, c)
                if best is not None:
                    c = best[1]
                    nm = str(c.get('name') or c.get('title') or '').strip()
                    tr = _fnum(c.get('score'), 0.0)
                    lines = _clean_candidate_lines(c.get('lines') or []) or None
                    if not lines and nm:
                        lines = _lyric_for(it, nm, 240.0)
                    if lines and nm:
                        return {'ok': True, 'name': nm, 'score': min(0.95, max(0.5, tr / 100.0 if tr > 1 else tr)),
                                'lines': lines, 'source': c.get('source') or 'snippet_search'}
            # 2) 歌名/提示直搜
            nm_hint = hint or (candidates[0] if candidates else '')
            if nm_hint:
                lines = _lyric_for(it, nm_hint, 240.0)
                if lines:
                    return {'ok': True, 'name': nm_hint, 'score': 0.55, 'lines': lines, 'source': 'hint_lyric'}
        except Exception:
            pass
        return {'ok': False, 'error': 'not_identified'}

    def _lyric_for(it, name, dur_hint):
        try:
            import compilation as _comp
            lines, match_title, pid = _comp._best_lyric_for_song(name, float(dur_hint or 240.0))
            clean = _clean_candidate_lines(lines)
            if clean:
                return clean
        except Exception:
            pass
        try:
            import lyrics as _lyr
            cache_key = 'longmix_song_' + re.sub(r'[^0-9A-Za-z\u4e00-\u9fff]', '_', str(name))[:40]
            cur = _lyr._read_cache(cache_key)
            if isinstance(cur, dict) and cur.get('lines'):
                return _clean_candidate_lines(cur.get('lines'))
        except Exception:
            pass
        return None

    def _energy(it, start, end):
        if not use_energy:
            return []
        try:
            import compilation as _comp
            dur = _duration_of(it)
            pack = _comp._stream_full_flux(it, dur, _item_key(it))
            if not pack:
                return []
            flux, avg, dt = pack
            th = (avg or 0.0) * 0.35
            out = []
            i0 = max(0, int(start / max(dt, 0.01)))
            i1 = min(len(flux), int(end / max(dt, 0.01)))
            run = None
            for i in range(i0, i1):
                quiet = flux[i] < th
                if quiet and run is None:
                    run = i * dt
                elif not quiet and run is not None:
                    if i * dt - run >= 2.0:
                        out.append([round(run, 2), round(i * dt, 2)])
                    run = None
            return out
        except Exception:
            return []

    def _archive_get(it):
        if callable(archive_override):
            try:
                return archive_override(it)
            except Exception:
                return None
        # 1) lyric_archive（W9-D）：长混剪完成档案 + 正式歌词缓存（W12 接入）
        try:
            import lyric_archive as _la  # type: ignore
            ent = _la.get_entry(_item_key(it) or key, getattr(_la, 'OP_LYRIC_GEN', 'lyric_generate'), it)
            er = (ent or {}).get('result') or {}
            if (isinstance(er, dict) and str(er.get('source') or '') == 'long_mix'
                    and int(er.get('lines_count') or 0) > 0):
                try:
                    import lyrics as _lyr
                    d = _lyr._read_cache(_item_key(it) or key)
                    if isinstance(d, dict) and isinstance(d.get('lines'), list) and d.get('lines'):
                        out = dict(d)
                        out['long_mix'] = True
                        out['long_mix_done'] = True
                        out['source'] = 'long_mix'
                        return out
                except Exception:
                    pass
        except Exception:
            pass
        # 2) 其他兼容档案函数名（旧占位约定）
        try:
            import lyric_archive as _la  # type: ignore
            for fn_name in ('get_archive', 'lookup', 'get', 'read', 'load', 'get_frozen', 'lookup_lyric'):
                fn = getattr(_la, fn_name, None)
                if callable(fn):
                    d = fn(it)
                    if isinstance(d, dict) and d.get('lines'):
                        return d
        except Exception:
            pass
        # 3) 现有歌词缓存（同视频已算过不重复）
        try:
            import lyrics as _lyr
            d = _lyr._read_cache(_item_key(it) or key)
            if isinstance(d, dict):
                return d
        except Exception:
            pass
        return None

    def _archive_put(it, result):
        if callable(archive_override) and hasattr(archive_override, 'put'):
            try:
                archive_override.put(it, result)
            except Exception:
                pass
        # 1) 写正式歌词缓存（仅完成时调用；含拼音注音/ lyric_ver）
        try:
            import lyrics as _lyr
            res = dict(result)
            res['key'] = res.get('key') or _item_key(it) or key
            res['lyric_ver'] = getattr(_lyr, 'LYRIC_CACHE_VER', res.get('lyric_ver'))
            try:
                _lyr._attach_phonetics(res)
            except Exception:
                pass
            _lyr._write_cache(_item_key(it) or key, res)
        except Exception:
            pass
        # 2) 写 lyric_archive 完成档案（OP_LYRIC_GEN；二次进入 0 ASR 复用依据）
        try:
            import lyric_archive as _la  # type: ignore
            fn = getattr(_la, 'record_result', None)
            if callable(fn):
                rr = dict(result)
                rr['ok'] = True
                rr['source'] = 'long_mix'
                rr['lines_count'] = len(rr.get('lines') or [])
                if rr.get('ts') is not None:
                    rr['cache_ts'] = float(rr.get('ts') or 0)
                fn(_item_key(it) or key, getattr(_la, 'OP_LYRIC_GEN', 'lyric_generate'), rr,
                   item=it, source='auto', manual=False, note='长视频动态拼接歌词完成（long_mix）')
                return
        except Exception:
            pass
        # 3) 旧占位函数名兼容
        try:
            import lyric_archive as _la  # type: ignore
            for fn_name in ('save_archive', 'put', 'save', 'write', 'freeze', 'save_lyric'):
                fn = getattr(_la, fn_name, None)
                if callable(fn):
                    fn(it, result)
                    break
        except Exception:
            pass

    def _store_path():
        return os.path.join(_prod_store_paths(key), _prod_safe_key(key) + '.long_mix.json')

    def _store_load(k):
        try:
            p = os.path.join(_prod_store_paths(k), _prod_safe_key(k) + '.long_mix.json')
            if os.path.isfile(p):
                with open(p, 'r', encoding='utf-8') as f:
                    return json.load(f)
        except Exception:
            pass
        return None

    def _store_save(k, state):
        try:
            p = os.path.join(_prod_store_paths(k), _prod_safe_key(k) + '.long_mix.json')
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + '.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(state, f, ensure_ascii=False)
            os.replace(tmp, p)
        except Exception:
            pass

    def _llm_assist(it, seg_meta, asr_lines, opts=None):
        """分段级 LLM 找词（W43）：仅 enabled 时才惰性导入 llm_lyric_bridge；缺模块/异常/超时全部吞掉返回 None 回退原逻辑。"""
        o = dict(opts or {})
        if not o.get('enabled'):
            return None
        try:
            import llm_lyric_bridge as _llm_b
            fn = getattr(_llm_b, 'run_for_item', None)
            if not callable(fn):
                return None
            seg = dict(seg_meta or {})
            base_key = _item_key(it) or key
            s_start = int(_fnum(seg.get('start'), 0.0))
            s_end = int(_fnum(seg.get('end'), 0.0))
            seg_item = dict(it or {})
            seg_item.update({
                'key': '%s#seg_%d_%d' % (base_key, s_start, s_end),
                'bvid': str((it or {}).get('bvid') or base_key),
                'title': str(seg.get('name') or seg.get('name_hint') or (it or {}).get('title') or '长混剪分段'),
                'desc': str((it or {}).get('desc') or '长混剪/合集分段；本段为 ASR 粗文本，需要大模型找原词并逐句对齐'),
                'duration': round(max(1.0, _fnum(seg.get('end'), 0.0) - _fnum(seg.get('start'), 0.0)), 2),
            })
            provider = o.get('provider')
            if str(provider or '').strip().lower() in ('', 'auto', 'none', 'default'):
                provider = None
            kw = {'asr_lines': [list(x) for x in (asr_lines or [])], 'provider': provider}
            if o.get('timeout_sec'):
                kw['timeout'] = float(o.get('timeout_sec'))
            if o.get('max_tokens'):
                kw['max_tokens'] = int(o.get('max_tokens'))
            return fn(seg_item, **kw)
        except Exception:
            return None

    def _meta_songid(it, asr_lines, opts=None):
        """W53：简介/评论区歌名 → LLM 分析 + ASR 多证据（惰性导入；异常/超时静默返回 None 走原逻辑）。"""
        try:
            o = dict(opts or {})
            if not o.get('enabled', True):
                return None
            import long_video_meta_songid as _ms

            def _read_asr(itm):
                try:
                    import smart_lyric as _sm
                    d = _sm.read_cached_asr(itm, max_sec=0)
                    if isinstance(d, dict) and d.get('lines'):
                        return {'lines': d.get('lines') or []}
                except Exception:
                    pass
                return None

            return _ms.run_meta_songid(it, asr_lines=asr_lines, deps={'read_asr': _read_asr}, config=o)
        except Exception:
            return None

    _PS_CACHE = {}

    def _platform_subtitle(it):
        """W110：只读拉取 B 站原声 CC/AI 字幕（复用 lyrics._prov_bilibili，经 tm.run_daemon 限时且禁本地 ASR，不写歌词缓存）。"""
        k = _item_key(it or {}) or key
        if k in _PS_CACHE:
            return _PS_CACHE[k]

        def _go():
            import lyrics as _lyr_b
            try:
                qs = _lyr_b._queries_for(it, '') or []
            except Exception:
                qs = [str((it or {}).get('title') or '')]
            return _lyr_b._prov_bilibili(it or {}, qs)

        res = None
        try:
            import lyric_task_manager as _tm_ps
            r, err = _tm_ps.run_daemon(_go, timeout=12.0, forbid_local_asr=True)
            res = r if (err is None and isinstance(r, dict)) else None
        except Exception:
            try:
                res = _go()
            except Exception:
                res = None
        if len(_PS_CACHE) < 64:
            _PS_CACHE[k] = res
        return res

    deps.update({
        'clock': _clock, 'capability': _capability, 'discover': _discover if use_discover else None,
        'asr_read_cached': _asr_read_cached, 'asr_transcribe': _asr_transcribe,
        'energy_boundaries': _energy if use_energy else None,
        'identify': _identify, 'lyric_for': _lyric_for, 'excerpt_pool': _excerpt_pool,
        'whole_candidate': _whole_candidate,
        'platform_subtitle': _platform_subtitle,
        'archive_get': _archive_get, 'archive_put': _archive_put,
        'store_load': _store_load, 'store_save': _store_save,
        'emit': emit,
        'llm_assist': _llm_assist,
        'meta_songid': _meta_songid,
    })
    return deps
