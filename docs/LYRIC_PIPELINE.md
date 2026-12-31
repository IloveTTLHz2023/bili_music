# bili_music 最终交接（2026-12-31）与生产歌词系统说明

## 1. 当前生产运行态
- 后端主服务：8766，`pythonw -X utf8 app.py`，当前监听 PID **7192**（12-31 经资源管理器启动器重启，`/api/_ping1` rc=0 且 `_dbgproc?do=nw` 为 `[0,0,0]`，已加载全部 W85 sung_excerpt 与路径统一代码），已加载 W50/W52/W78/W79/W80 及歌词修复）；`/` 200。
- 本地选词模型：18206，MiniCPM5-1B，PID **8564**，`/health` 返回 `{"status":"ok"}`。
- 其余常驻：18205/8091/18341 未动；测试用 Marlin/4B 服务已停止，Marlin 权重已删。
- 8766 重启：仅允许停监听 8766 且 CommandLine 核实含 `bili_music\app.py` 的进程；勿动 `input_recorder.py`、18205/18206/8091/18341。
- 版本口径：公开仓库 **v0.10**（不是 0.1.0-alpha / Beta）；GitHub: https://github.com/IloveTTLHz2023/bili_music 。仓库只放脱敏源码/文档；**禁止上传含 B 站 ID、浏览器标签/书签的截图**。

## 2. 本轮收尾（W52，已核实完成）
- 提示词工程：10 个 1B small 提示词变体 A/B 后仅采纳「候选头追加 `|较视频±Ns`」相对时长差（`~/.trae-cn/skills/lyric-llm-web-align/scripts/compact_prompt.py`，仓库快照 `skills/compact_prompt.py`）；29-case 基准 22 正确/2 错版/4 弃答/0 逃逸，F1 **0.7799→0.7921**，无退化。
- Marlin-4B IQ3_M 四组配置最好仅 17 正确/5 错版/F1 0.7597，延迟更慢，不替换默认 1B；权重已删除。
- 歌词面板「B站云字幕」「本机识别」已可用：点击未生成的 bcut/asr 行会真正发起云识别/本地全 ASR 并应用结果，完成后自动刷新面板（W52 标记在 8766 页面中存在）。
- P6 自动切换（`lyric_asr_autoswitch.py` + `lyric_orchestrator.run_auto_pipeline`）：平台原词失败后先尝试 B站云字幕（缓存→auto_eligible→限时等待→cloud_pending），再退本地全 ASR；开关 `BM_ASR_AUTOSWITCH=0` 关闭、`BM_DISABLE_CLOUD_ASR=1` 关云字幕、`BM_ASR_SWITCH_CLOUD_WAIT`/`BM_ASR_SWITCH_LOCAL_MIN` 调预算。
- 验收：`wave52_out/test_asr_autoswitch.py` **9/9 PASS**；`w52_smoke.py` 9/9 PASS（已记录）；production `player.html`/`lyric_orchestrator.py`/`lyric_asr_autoswitch.py` 与公开包已同步。

## 3. 生产歌词系统：何时用什么能力
入口：`lyric_orchestrator.get_unified_lyrics(item, force_refresh, allow_local_asr, async_asr, ...)`，单 key 单任务、分支互斥、缓存优先。

1. **前置闸门**：`lyric_quality_policy`（W74）+ `smart_lyric.classify_video`
   - 字幕服务关闭/不可见/游戏重负载时直接不生成；纯音乐/无人声/非音乐视频跳过歌词；`force` 可手动放行。
2. **分支路由**（`lyric_task_router`）：
   - **多歌混剪 mashup**：标题/时长满足短中时长多歌混剪（`mashup_lyric`），走参考词/原词抽取+ASR锚点。W79 增加**单曲翻唱保护**（含翻唱/cover 且无串烧/合集/多首特征时不走 mashup）；W79 对 REMIX/纯音乐且混剪<4行按 `instrumental` 返回空歌词不再展示噪声。实测单曲翻唱 `BV1ABxxeNEsU` → lrclib 63句 Daydream café；REMIX `BV17MH1zcEJx` → instrumental 0句。
   - **长混音/串烧/超长歌单 long_mix**：时长≥900s 或标题/字段显式歌单；按歌单名规划分段、复用 ASR 缓存、逐段取原词并贴合时间轴；档位 full/fast/survival（按硬件/策略选）。修复 38首 10069s `BV1CGZxBpEpX`：38段 1689句、约20秒（复用已有全片 ASR 缓存）；首次无缓存会慢很多，survival 为降级定位。
   - **普通单曲**：`run_auto_pipeline` 按阶段执行。
3. **普通单曲阶段**：
   - P1/P1b：B站现成 CC/AI 字幕（bilibili/bcut）优先。
   - P2：多平台官方 LRC（网易/酷狗/酷我/咪咕/LRCLIB），候选打分+版本/时长/语种/覆盖校验；LRCLIB `/api/get` 精确查询（带时长）默认开；W79 对两段式手动查询（如 `WAVE niki`）先 `/api/get?track_name&artist_name` 精确命中+加权，避免同名曲。
   - P4：允许本地 ASR 时用 faster-whisper/本地模型做全曲或片段 ASR + 强制对齐/重打轴；新 Skill 对齐仅实验可选，默认不替换旧主链。
   - P5：大模型选词/选行（`llm_lyric_bridge` / `optimized_workflow` / `lyric_llm_router`）；本地默认 MiniCPM5-1B（18206），按档位/可用性回退 1.7B/2B/4B/9B 或在线 API；1B small 档带「较视频±Ns」提示；护栏保证不编造原词。强制 AI 全流程 `force_ai_engine` 的人声分离默认不勾选（可选）。
   - P6（W52）：`lyric_asr_autoswitch`——云字幕优先（排除纯音乐/日语疑似/超15分钟/确认无人声），云失败/超时/不适用切本地全 ASR；云字幕在跑可 `cloud_pending` 前端轮询自动升级。
   - 末尾兜底：partial LRC / bitran / 翻译轨 / 不可靠标记；翻译由 `lyric_translate_multi` 等生成，机器翻译不覆盖原词。
4. **资源/降级策略 W56**：按硬件内存、当前是否播放、全屏/特效重负载、perf_hot 选 L0/L1/L2/L3。L2 默认跳过本地 ASR/重活动、L3 只现成字幕/缓存；**手动 force + allow_local_asr 在 L1/L2 非过热时放行 ASR/重打轴**（W79 修复）。开关 `BM_QUALITY_POLICY_ENFORCE`、`BM_ASR_AUTOSWITCH`、`BM_LRCLIB_GET`、`BM_AMLL`（默认关）等可回退。
5. **UI 手动入口**：歌词面板「歌词源」支持多源；「生成字幕」统一入口按难度自动选策略；「颜色/字号/动效/注音/译文」只是展示层（W79 修好字内填色四模式）；W52 让「B站云字幕」「本机识别」选项可直接点击触发。

## 4. 实际效果（据现有实测与线上样本）
- **热门有官方 LRC 的歌**：秒级（约1–3s）返回20–80句带时间轴歌词，多数直接命中正确版本；常见问题是同名/短片段/翻唱选错候选，需要重选或强制生成。
- **1B 选词基准（29-case）**：正确22 / 错版2 / 弃答4 / 逃逸0 / 其他1，F1 0.7921，约0.4s/首；主要错误来自 prescreen 短片段时长惩罚不足（F01）、top_k=3 边界截断（F02）、1B JSON 稳定性（J03）和前置弃答（G/I类）。
- **无官方词/冷门翻唱**：平台原词失败→P6 云字幕（若可用，通常十几秒级）或本地全 ASR（GPU 约30–75s/首，CPU 更慢）；ASR 时间轴准、歌词文本可能有同音错字；未被识别的纯音乐/REMIX 会返回无人声标记，不再塞2句噪声。
- **长混音/38首歌单**：有缓存 ASR+有序歌单时约20s出全片 1689句，38段覆盖；没有缓存或歌单缺失时耗时明显增加，低档 survival 是比例定位、低置信。
- **多歌混剪**：有现成参考词/原词来源时效果较好；缺参考词时只能靠 ASR+发现，质量下降；单曲翻唱已不再误走 mashup。
- **不同场景**：K歌/展示走更严格对齐与质量策略；日常听歌走轻量快速路径；后台/游戏时自动降档或不生成；手动生成字幕可覆盖 L2 默认让路。整体定位是“多数常见歌秒级可用，难歌有平台词+云ASR+本地ASR+LLM多层回退，但不保证冷门错版100%正确”。

### 4.1 长混剪 W85：按全片人声证据裁剪原词（sung_excerpt）
- **问题**：旧版 CPU/降级档（survival）只读到前 ~150s 的 31 句残缺本地探测 ASR 就短路返回，随后用 `extrapolate_lrc_lines` 外推铺满、`timed_shift` 整首平移、`place_lines_proportional` 按比例硬铺，导致大量「根本没唱的原词」和 B 站 AI 同音错字混入歌词；评论歌单错别字（弹窗/赤怜）还搜不到正确 LRC。
- **证据来源（零新增 GPU、零常驻守护）**：`_asr_read_cached` 仅当本地缓存 ASR 覆盖 ≥85% 时长时才采用，否则拉取 B 站平台 AI 字幕（全片人声时间证据，1s 级返回；文本错字不直接上屏）。超长无平台字幕视频复用本机已缓存的全片 Whisper ASR。
- **对齐与文本来源**：候选原词池 = 按歌名宽搜（netease/kugou/kuwo，歌名分放宽）+ 用证据原句反搜网易云歌词正文（`stype=1006`）双路并行，按文本哈希去重；对每条候选 LRC 做字符流 `SequenceMatcher` 连续块锚定（切小唱段解决副歌回跳互不抢占），只保留匹配行与时间跨度吻合的 ≤2 句相邻漏检行；最终上屏文本 100% 来自 LRC 原词。
- **安全收口**：survival 生产段只走 `_run_sung_excerpt_segment`，匹配不到则留空封口；普通段在 `sealed` 时优先走同一方法。外推铺满与比例硬铺函数已物理删除。
- **缓存治理**：`MODULE_VERSION = longmix-1.2-sungexcerpt`，结果带 `long_mix_alg` 标记；旧 survival 缓存与 `.long_mix_state` 断点自动视为未完成并重建，无需手删用户文件。

## 5. 修改历程 / 更新日志摘要（近期）
- **W73**：统一外观面板（特效/布局文字美术，首页与舞台作用域隔离）；**W76/W77**：K歌 UI/自动画面组/两行双语注音（但 K歌仍重做中，首页入口隐藏）。
- **W50**：屏保全屏提示/默认清晰 MV 迁移/歌词居中/退出恢复 override/隐藏首页动画暂停。
- **W78/W79/W80**：首页封面卡只保留「屏保听歌/桌面背景」；字幕填色四模式生效；自动特效 StageAuto 字段归一化守卫；删除封面环绕无音频时的正弦时间项呼吸膨胀（W80），黑胶/CD 仅旋转。
- **歌词修复**：38首超长歌单分段拼接（longmix-1.1）；手动 force+allow_local_asr 在 L2 放行；单曲翻唱保护；REMIX instrumental 守卫；LRCLIB 两段查询精确 get；此前已合入版本一致性/漏行/AMLL 可选/LRCLIB_GET 默认开等。
- **W52**：1B 提示词相对时长增强（F1 0.7921）；Marlin-4B 评测不替换；歌词面板 B站云字幕/本机识别可用；P6 云字幕↔本地全ASR自动切换上线，9/9 单测 + 9/9 无头验收。
- **工程/发布**：GitHub 公开仓库 v0.10（MIT，README/CHANGELOG/docs/Release 源码包）；隐私事故修正（撤下含个人信息截图并重写历史，今后只用自截打码图）；第一阶段结构重整 `bili_music/{lyrics,asr,media,platform,server}` + 根 shim。

## 6. 后续 AI 交接规则与待办
- **K 歌界面铁律**：未修好期间禁止新建任何 K 歌 UI 实例/窗口/歌词层/面板/状态对象/定时器；只复用已有 `#fxStage.ktv-lyr-host`、`#mvWin`、`#bmKtv24Root/#bmKtv24Sheet`、`#ktvLayer`、W73/W76/W77 做排版/映射/按键逻辑。
- 禁止上传含个人信息的截图；只用自截并打码 B站 ID/浏览器栏的图；不重启 18205/18206/8091/18341；8766 重启用安全脚本并核实进程；改文件先备份、注意 CRLF/LF。
- 已知下一步：F01 prescreen 短片段时长惩罚、F02 top_k 边界放宽/同分扩展、J03 1B JSON 稳定性、G/I 前置弃答；WAVE 类同名曲可继续完善自动 query 拆分排序；多歌混剪缺参考词质量；K歌界面复用组件修复；公开包文档/截图后续补（只补打码图）。
- 工作记录/报告：`work/auto_plan/`（HANDOVER_20261228.md、DEPLOY_LOG_20261228.md、lyric_recent_iter_20261230.md、KTV_NO_NEW_INSTANCE_RULE_20261228.md、本文件）；W52 原始报告 `C:/Users/IloveTTLHz/Documents/Trae-CN/temp_20261223_01/wave52_out/report_w52.md`。
