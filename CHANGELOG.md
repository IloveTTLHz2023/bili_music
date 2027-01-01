# 更新日志

本项目采用 `v0.10.x` 作为首轮公开迭代版本。每个版本只记录**已实际完成并可验证**的改动；未完成事项放在 `docs/STATUS.md` 与 `docs/ROADMAP` 中，不写成已完成。

## Unreleased

### 2027-01-01 W96：歌词误判混剪（《雨爱》DJ 版）/ 识曲超尾 / 版本放行
- `mashup_lyric.parse_mashup_title`：标题「A VS B（X版）」（如「【周叔回战】克莱恩VS阿蒙（雨爱版）」）中括号 X 版是单曲版本标注、正文 VS 为对阵/主题，不再误判为两首歌混剪；通用版本词（完整版等）不触发，真正多歌混剪（含《》/x/& 分隔）不受影响。
- `lyrics._queries_for`：查询词中「X版」自动去「版」并把 X 提为前部查询词（雨爱版 → 雨爱）；`_ne_real_lines` 过滤「已获得正版授权」声明行。
- `lyric_orchestrator`：识曲缓存歌词超尾（末行 116.5s > 视频 95s）不再免确认直接采用；标题「（X版）」与候选歌名一致时放行同曲 DJ/Remix 候选（其它无标注仍按原规则拒绝）；LRC 并发池按配置 lrc_timeout 等待而非硬编码 8s。
- 验证：BV1EEJ26LEFo 自动管线由「mashup 21 句 ASR」改为网易云 `雨爱 - DJ冷冰冰` 19 句原词（3.12→82.41s）；缓存重生成（备份 `*.bak_before_w96_fix_20270101`）；单测 97 OK（新增 `tests/test_w96_version_bracket.py` 10 例），回归 5/5、13/13、5/5。

### 2027-01-01 W93-B：大模型猜词补句模式 + 手动生成优先级（子代理）
- **新模块 `llm_guess_fill.py`**：大模型猜词补句——输入 ASR 时间轴转写 + 曲目信息 + 已知/候选原词，1B 本地模型（串行、恒不写缓存）猜出读音近似、语义连贯的歌词行，每行带 `conf/guessed/asr_sim` 标注。`mode='auto_no_orig'`（默认，仅无可靠原词场景启用）+ 分场景开关（no_orig/asr_only/manual_request 默认开；cover_adapted/mashup/medley_segment/long_mix_segment 默认关）；配置 `llm_guess_fill.json`（env `BM_GUESS_FILL_CFG`）。
- **分级实测（真实 1B）**：有原词固化曲不触发（防污染）；无原词补 25 行全锚定 ASR 时间轴；改编歌 35 行猜回普通话原版正确词；纯音乐零行且不调用模型。极端结论：纯音乐/有原词禁用；英文幻听多的 ASR 是 1B 弱项（建议升档 provider）。
- **手动生成优先级**（`lyric_orchestrator.py`，备份 `*.bak_before_w93b_manualguess_20270101`）：`manual_override=True`（仅手动生成入口传入）绕过 P0 固化锁 / W74 闸门 / unreliable 保护；生成结果为**会话级未固化暂存**（`store/peek/clear_manual_ephemeral` + `get_unified_lyrics(use_ephemeral=)`），**不覆盖固化缓存**；一键固化 `confirm_manual_ephemeral`（复用 confirm_lyrics）后才生效；猜词补句钩子接入手动路径。
- 测试：新增 `tests/test_w93b_manual_guess.py` 11 例（三语义全覆盖），unittest discover 80 OK、回归 5/5 + 13/13 + 5/5。

### 2027-01-01 W93-D：非驻留大模型档闲置自动卸载（懒加载收敛）
- **盘点**：8766 启动本身已精简（必需项：主服务、1B 常驻模型、每日推荐调度、perf_guard 采样；ASR watcher 已被启动脚本禁用；AI 能力本就是请求内懒 import）。真正浪费 = **非驻留大模型档（9B/4B/3B 等）调用拉起后永不卸载** + state 残留陈旧 PID。
- **改动**（`model_auto_tier.py` + `app.py`，备份 `*.bak_before_w93d_lazy_20270101`）：新增闲置自动卸载机制——`lazy_model_cfg.json` 配置（默认 20 分钟 TTL / 60s 巡检 / 可开关）、`record_tier_usage`（三条成功路径均记录使用时间）、`reap_once`（只回收本模块登记 + 命令行核实 + 非驻留 + 闲置超时的 llama-server；**驻留档 18205/18206/8091 永不触碰**）、`ensure_reaper_started` daemon 线程；main() 启动 reaper（异常不阻断主服务）。
- 验证：1B 复用 18206 成功且记录使用；reaper 干跑只清陈旧登记；1B GPU ≈0.7-1GB（远低于 1/5×16GB）；新增 `tests/test_w93d_lazy_unload.py` 12 例（全注入式），单测全过。回滚：还原备份或 `lazy_model_cfg.json` 设 `enabled:false` 即时生效。

### 2027-01-01 W94：动次打次「跟歌曲节拍」模式修复（锁定兜底 + 拍带折叠 + PLL 防漂移）+ 强度感知修复
- **tempo 模式锁定率与准确性**（`static/player/bmCoverFxW21Js.js`，备份 `*.bak_before_w94_tempo_20270101`）：6 首真实歌曲离线全流程仿真发现——① 2/6 首相位相干 R 从未过 0.42 门槛 → 永远退回实时频谱行为（用户感知「选了模式没反应」的根因）；② 锁定后无修正机制，初估 5% 误差长期漂移（网格命中率仅 20%~59%）。修复：R 门槛 0.36 + **20 秒兜底强制锁定**（历史最优候选，6/6 可锁）+ **拍带折叠 75~140 BPM**（8 分音符/半拍结构折叠回「动次打次」体感速度）+ **锁后 PLL 轻量校准**（每 100ms 读频谱只跑 onset 检测，相位 0.25/周期 0.03 微调，防漂移）。
- **强度感知**：`scaleInc`/`glow` 的固定封顶 0.14 导致强度 40%→100% 视觉几乎无变化（用户感知「强度调了没用」的根因）。封顶改为随增益扩展（scaleCap=0.10+0.06×gain，辉光上限 ×(0.6+0.4×gain)），0→100% 梯度明显。
- 验证：node --check、`smoke_w91_mode`（链路/面板/注册表 28 参数、0 页面错误）通过；离线 6 首 5 直接锁 + 1 兜底锁、半拍网格命中率 48%~95%（PLL 收敛上限）。

### 2027-01-01 W92：长/短多曲串烧专项治理（子代理第 3 期）——书名号计数、弹幕名过滤、头部空洞守卫；38 串烧 full/excerpt 实测对照
- **样本集 19 key**（`runs/w92/sample_set.json`）：长串烧-剪辑拼接 3（含 kpop 韩语）、长串烧-完整串播 9（中/日/粤）、短 mashup 4、语言补充 3（粤/韩），覆盖中/日/韩/英/粤五种语言。
- **根因 top3 与通用修复**（均有真实数据重放对照 + 单测，备份 `*.bak_before_w92_medleyfix_20270101`）：
  1. **F1 `medley_router.parse_claimed_count`**：书名号串烧标题（如《A》《B》《C》…）无「N首」字样时解析不出段数 → 走旧版单曲硬铺（10 首古风串烧 recall 0.027，整份缓存只是第一首线性拉伸）。修复：书名号计数兜底（null→10）。接入 `compilation.py`。
  2. **F2 弹幕吐槽名过滤**：kpop 30 首串烧的 11 个段落名全是「纯路人刷到了」类弹幕 → 选源必失败。修复：compilation 与 long_mix_lyric 双层过滤弹幕吐槽名。
  3. **F3 `LongMixScheduler._guard_head_gap`**：评论区歌单无时间轴 → 头部 240s 整块无词（79% 缺句）。修复：收尾头部空洞守卫，补回实证可唱段（kpop 案例补 56 行；已覆盖时零影响）。
- **38 串烧档位实测对照（`BV1CGZxBpEpX`）**：full 档（用户选定）重生成 1284 句 / ASR 召回 0.588 / 支持 0.813；W87 excerpt 档离线 1463 句 / 0.846——**full 档本次实测劣于 excerpt 档**（V1 的 1740 依赖当日选源状态不可复现；风筝/不染/炫境/天若有情等 10 段召回 <0.4，这些段 excerpt 档曾修到 0.74~0.86）。档位选择留待用户决定（`BM_LONGMIX_LYRIC_MODE` 环境变量，启动脚本已带 `full`）。
- **测试**：unittest 27 OK（新增 `tests/test_w92_medley_fixes.py` 12 例）、5/5、13/13、5/5。未重启服务、未写任何歌词缓存（除 38 串烧由主代理触发的重生成）。

### 2026-12-31 W91：动次打次卡顿修复 + 「跟歌曲节拍 / 跟低音」双模式；歌词线 AIZO 选源修复 + 38 首串烧 `lyric_mode` 回退开关
- **动次打次性能修复（`static/player/bmCoverFxW21Js.js`，备份 `*.bak_before_w91_perf_20261231`）**
  - 删除被覆盖的历史重复 `installBeatEvents`/`init` 死代码块（约 1.4KB 每次加载白跑的重复监听器注册）。
  - `onFrame` 重写降载：`sceneTargets()` DOM 查询改为 0.5s 缓存（`sceneTargetsCached`），静置路径（`env≈0`）只写必要样式；开关/切歌/暂停时立即停 rAF。
  - 静音实测（`diag_perf`）：三阶段（关 / 开+播放 / 开+面板）全部 **0 长任务**，帧间隔 p95 ≤ 29.5ms、fps 105~138；`w21Beat` 帧回调被 SMP 节流到 ~30 次/秒，关闭时基本不跑（30s 仅 2 次）。之前测试时让扬声器出声的 55Hz 探针已全部改为 0 增益静音输出（`w88_fx/*.py`，不会真正发声）。
- **「节拍来源」双模式（用户可选，W73 外观面板新增下拉）**
  - `tempo`（默认，跟歌曲节拍）：先用宽带 onset 的**相位相干估计**（0.28~0.92s 周期扫描，R≥0.42 且连续 2 次一致才锁定）识别本曲 BPM/相位，之后**不再读频谱**（`__bmBeatNeedAudio=false`），只按 `audio.currentTime` 固定网格出拍——最省电、节奏规整。锁定失败自动退回实时检测。
  - `audio`（跟低音 / 全频谱响度）：每帧实时检测鼓点（W90 宽带谱通量 + median/MAD 阈值 + 170ms 不应期）。
  - 模式经 `__bmCoverFxW21.setMode/getMode`、`__bmParams` 适配器参数 `beatMode`、W73 面板下拉三处互通；存储进 `bm_w73_beat_v2.mode`。
  - 端到端实测（真实歌曲、静音输出）：`tempo` 模式 25.4s 锁定 95 BPM 后稳定出拍（43 次）；`audio` 模式 37 次出拍、env 峰值 0.655、光晕/缩放/环绕全部响应。
- **歌词线（子代理第 2 期，全部为通用规则、非单曲特例）**
  - **AIZO 选源修复**（`lyrics.py` + `lyric_orchestrator.py`，备份 `*.bak_before_w91_lyricfix_20261231`）：中文句子标题里**整词点名拉丁歌名**（如「把AIZO放大点声」）时，四道「中文曲名保护」闸（语种版本守卫 / `_lang_bonus` −30 / `_own_name_score` 压分 / ASR 旁证否决）逐级误伤真实候选。新增 `_title_latin_name_hit`（≥3 字符纯拉丁整词 + 泛词表 + 「AのB」排除），4 处接入；离线重放《AIZO - King Gnu》85 行从被拦 → 140.93 分第一且过 ASR 闸门，负例（精卫、`Anonの雨爱`、泛词）仍正确拦截。
  - **错题集 275 → 1028 条**：把用户全部歌词操作记录（lyric_archive + events，去重 1000 key）收进错题集；全量回归 PASS 29 / FAIL 2（W90 遗留，需联网）/ SKIP 17 / OPEN 980（无金标待判）。
  - **38 首串烧退化定位 + 回退开关**（`long_mix_lyric.py`）：「1300 句之前的最好版本」= W85 `excerpt` 裁剪之前（1740 句整铺）；W85 起 `align_sung_excerpt` 人声证据裁剪 1740→1357，正确清掉 349 句错位噪声但丢了 48 句真唱句、挪了 176 句；W87 放宽阈值（代码已在生产、缓存未重生成）离线 1463 句 / 召回 0.846。新增 `lyric_mode` 开关（默认 `excerpt`；`full`/环境变量 `BM_LONGMIX_LYRIC_MODE=full` 回旧版整铺），新增 `tests/test_w91_lyric_mode.py`（4 例）。
  - 测试：unittest 15 OK、5/5、13/13、5/5 全过。

### 2026-12-31 W90 续：T1-S3 起步（外观面板动次打次读数修正 + `__bmParams` 适配器参数 + 外观场景 20 项登记）
- **W73 外观面板「动次打次」复选框与强度读数（`static/player/w73AppearJs.js`，备份 `*.bak_before_w90_t1s3_20261231`）**
  - 复选框只反映**手动开关**（`getScenePrefs().manualEnabled`），不再被自动挡 `effective enabled` 顶亮；自动挡生效但手动未选时面板显示未勾选。
  - 强度滑条读写手动存储值 `strength`，不再在拖滑条时顺带把手动开关打开；共享场景（`syncScenes`）开启时首页面板取共享空间（fs）读数。
- **`static/player/bmParamRegistry.js` 新增「适配器型参数」（备份 `*.bak_before_w90_s3_20261231`）**
  - `register({id, adapter:true, type, min/max/values, def, get(), set(v)})`：参数不自有存储键，读写委托给拥有该状态的模块；`get/set` 仍走统一类型归一、范围钳制与非法拒绝；`clear` 返回 false；`migrate` 跳过；`audit` 只做有效性校验（`invalid`）并入 `total`；`list` 带 `adapter` 标记。
  - 原有 7 个存储型参数行为不变（`smoke_w89_params.py` 语义保持）。
- **W73 外观场景参数 20 项登记（`appear.<field>.<home|ktv>`，10 字段 × 2 场景）**
  - 字段：`bgFxOn / bgFxStyle / bgFxAlpha(10–100) / bgBlend / ringOn / ringStyle / ringLen(12–90) / coverOn / coverStyle(plain|vinyl|cd) / dim(0–90)`；数据仍落在 `bm_layers_main` / `bm_layers_fx` 与 `bm_w73_appear_v1.dim`，不改存储结构、不迁移旧值。
  - W73 旧控件 `applyCtl` 对已登记字段统一经 `__bmParams.set` 写入（校验/钳制/范围拒绝在注册表），写指定场景时临时切场景、写完还原，不影响当前面板作用域。
  - 冒烟 `work/w88_refactor/smoke_w90_params.py`：20 个适配器登记、`total 27`、`audit ok`；写 home 环开/封面 vinyl 后图层+存储+面板读数一致；非法 `coverStyle` 被拒且原值不变；`ringLen 999 → 90`；写 ktv `bgFxOn` 只落 `bm_layers_fx` 且面板 scope 不变；`dim 42 → opacity 0.42`；`clear` 适配器返回 false；0 报错。
  - 冒烟 `work/w88_refactor/smoke_w90_t1s3.py`：自动挡生效态 `effEnabled true / manualEnabled false → panelBeatOn false`；勾选保留手动强度 0.62；取消后 `userOff true`；手动关时拖强度 75 不顶开手动开关；`syncScenes` 下首页面板取 fs 共享值 0.80；0 报错。
- **真实歌曲复测（`probe_w89_real.py`）**：新增 `BV13b4y1v7vT`（39 onsets / 19.2s，2.03/s；`env max 0.94`，`env>0.05` 29% 帧；`scale` 最大 1.14、`translate` 160 种、`glow 0.14`、环绕脉冲 max 0.73）与 `BV15Esr6BE2U`（51 onsets / 24.4s，2.09/s；`env max 0.97`，29% 帧；`scale` 224 种、`translate` 211 种、`glow 0.14`、环绕脉冲 max 0.74）；与 `BV17MH1zcEJx` 一致：真实歌曲上动次打次稳定触发、环绕不再连续呼吸。
- 公开仓库同步：`static/player/bmParamRegistry.js`、`static/player/w73AppearJs.js`（本轮未改 `player.html`）。

### 2026-12-31 W90 动次打次驱动修复 + 拍点检测换成宽带谱通量 + 歌词系统首轮规则迭代
- **动次打次开启后无效果：驱动层两处断链（`static/player/bmCoverFxW21Js.js`，备份 `*.bak_before_w89_fixdriver_20261231`）**
  - `attachFrameDriver()` 里 `registerRenderer('bmCoverFxW21Beat', beatRenderer)` 引用了文件内从未定义的 `beatRenderer` → `ReferenceError` 被 try/catch 吞掉，主渲染帧兜底从未挂上；`beatRafSchedule()` 全文件无调用点 → `__bmAnim.isRegistered('w21Beat')` 为 false，真实播放时引擎 `frames` 恒为 0（面板开了也没反应）。已补 `beatRenderer()`（唤醒 rAF + ≥40ms 节流兜底），并在 `setPublic` / `init` / 事件监听（`bm25-beatfx-change`、`play`、`playing`）中调用 `beatRafSchedule()`；修正第二份 `installBeatEvents` 的 storage 分支还在读 v1 字段 `B.enabled/B.strength/userOff` 的问题。
  - 实机探针验证（隔离 profile，真实 `AnalyserNode` 192k/1024/0.68/-86..-24 注入 55Hz 脉冲）：修复前 `frames:0 / env:0`；修复后 `frames` 增长、`driver:'rAF-self'`，拍点写入 `scale 1.0→1.14`、`translate ±3.4px`、独立辉光层 `opacity→0.14`、`html.bm21-beat-on` 生效。
- **拍点检测重构（W21，备份 `*.bak_before_w89_onset_20261231` / `*.bak_before_w89_onset2_20261231`）**
  - 根因：192k 采样率 + `fftSize=1024` 下 `binHz=187.5`，原「低带=bin1 单频点」在真实歌曲里几乎恒定 0.8+（std≈0.03），「16 样本均值 flux」触发率仅约 1.0 次/秒（真实拍频约 2 次/秒），与参考拍网格 F1 仅 0.28。
  - 新法：`b60LowBand` 按真实频率覆盖 40~160Hz 对应 bin；新增 `b60WideBand`（40Hz~3kHz 带宽均值）；拍点改为「宽带相对近 150ms 谷底的 rise」对最近 1.2s 做 `median + 0.7·1.4826·MAD + 0.006` 稳健阈值，固定 170ms 不应期。周期估计从「相邻间隔 EMA」改为最近的 rise 自相关（lag 0.30~0.90s，抛物线插值，单位毫秒），补拍改为按学到的周期网格相位推进（最多 2 次，强度 0.45×），不再随漏检漂移。
  - 离线真实数据评测（浏览器采集 6 首真实歌曲的 20Hz 频点字节回放）：onset F1 0.28→0.50、触发率 1.0→2.4 次/秒；加入自相关周期 + 网格补拍的脉冲 F1 0.52、触发率 2.65 次/秒（旧间隔 EMA 补拍为 5.6 次/秒且相位漂）。
  - 端到端（隔离 profile 用生产同款分析器播真实歌曲并静音输出，开启动次打次 25s）：onsets 44（1.73 次/秒）、precision 0.45 / recall 0.37（@±95ms vs 离线参考拍网格）、`env max 0.73`、`env>0.05` 占 22% 帧、`scale` 最大 1.133、`translate` 180 种、辉光最大 0.14、环绕脉冲最大 0.73。
- **环绕特效「呼吸」收敛（`player.html` 内联 `fxShowStep`，备份 `player.html.bak_before_w89_ring_20261231` / `player.html.bak_before_w89_ring2_20261231`）**
  - 各款环绕绘制读取的 `st.bass` 由「连续低音 12/s 平滑（随歌曲动态缓慢涨落=呼吸）」改为 `min(0.55, bassFloor)×0.30 + st.pulse×0.66`：慢底只留 30% 且封顶，拍点包络（快起快落，约 50ms 时间常数）主导；无脉冲时回落静置，不再缓慢膨胀收缩。开关动次打次时环绕脉冲直接吃 W21 同一包络，关时走原兜底（真实歌曲上兜底几乎不误触发，`ring_fb` 0.01~0.24 次/秒）。
  - 实机探针（合成 55Hz 脉冲 400ms 周期）：A 阶段 6 次 onset 与脉冲一一对应（无同拍双触），`env max 0.87`、`scale 1.14`、`translate 峰值 ±3.4px`、`glow 0.14`；B 阶段关动次打次 3.2s 仅 2 次环绕脉冲。`smoke_w88_fx.py` 三形态（plain/vinyl/cd）与稳态 0 误触发、0 报错通过；`smoke_w88_split.py` 250 资源 / 106 外置脚本 / 203 样式表 / W73 面板 / 0 报错通过；80 个内联脚本 `node --check` 全过。
- **歌词系统规则迭代（子代理产出，2 轮；仅改 `.py`，均备份 `*.bak_before_w90_lyricfix_20261231`）**
  - 错题集归集 275 条（历史 cases 98 + 回归 11 + w86 24 + w87 26 + 近 4 天操作记录与 ASR 旁证 116）；ASR 真值 gold 4 首 + 对照矩阵；生产改动集中在 `lyrics.py`（LRCLIB `plainLyrics` 内嵌 LRC/元信息标签解析、署名/间奏行识别扩充、Whisper 长静音幻听模板过滤）、`mashup_lyric.py`（泛词表防假混剪、幻听模板）、`smart_lyric.py`（幻听模板）。离线重放：BV1KRCqzVEUw 对位召回 0.082→1.0（68→61 行、extra 0），BV16U4y1u7DY 错歌 3 句→0 句；存量缓存只读重放可清 184 行非唱词（46 key，未改任何缓存）。
  - 回归：`unittest discover` 11 OK、`test_lyric_matching_opt.py` 5/5、`test_mashup_lyric.py` 13/13、`test_coverage_guard.py` 5/5；错题集 275 例 PASS 28 / FAIL 2 / SKIP 17 / OPEN 228（OPEN 需联网重跑或夹具）。未修 2 例（选源版本错误、强制 AI 固化少尾段）根因与建议已记录。
  - 模型规模结论：本轮 0 GPU、未调任何模型；已有真实产出（9B 强制 AI 21 句截止 175.7s、ASR 实唱到 205s）说明「有没有唱全」不能靠模型规模解决，ASR 证据 + 覆盖校验才是主变量。

### 2026-12-31 W89 设置重做起步：参数注册表（数据层单一真源）+ player.html 继续外置
- **新增 `static/player/bmParamRegistry.js`（`window.__bmParams`，`w89-params-1`）**：设置重做 T1 的第一步（W86 `redundancy_plan.md` A1/B5 落地）。
  - 能力：`register/get/set/clear/migrate/audit/list/group`；读「主键 → legacy 旧键顺序兜底 → 默认值」，写「主键 + 旧键双写一个版本周期 + 复用既有 `window.__bmUiPrefsTouch` 同步」，数值/枚举带范围与白名单校验，加载时自动把旧键值迁移到主键（不删旧键）；`audit()` 输出 `legacy-only / legacy-diverge / invalid / group-multi` 冲突报告。
  - 不建 DOM、不建定时器 / rAF / 新网络请求；脚本在 `<head>` 最先执行（`<meta charset>` 之后）。
  - 首批登记 7 个低风险参数：`autoVol`(`bm_autovol_v1`)、`dmzone`(`bm_uni_dm_zone_v1` ← `uni_dm_zone_v1`)、`pmpure`(`bm_pm_pure_card_v1` ← `pm_pure_card_v1`)、`pmscale`(`bm_pm_card_scale_v1` ← `pm_card_scale_v1`, 0.6–1.4)、`lyricBoxH`(`bm_lyric_box_h` ← `lyric_box_h`, 0–520)、`ktvAccomp`(`bm_ktv_accomp_pref` ← `bm_ktv_audio_pref`/`bm_accomp_pref`)、`ktvMv`(`bm_ktv_mv_pref`)。
  - 接线点：纯净卡片/卡片缩放读写、弹幕显示区初始读 + 3 处写（含 `__bmDmSetZone`）、自动音量 `saveLS()` 改走注册表（补齐 `ui_prefs` 同步，对应 W86 A1-8）。外观/主题/特效域未动（W86 C 节）。
  - 冒烟（`smoke_w89_params.py`）：旧键兜底 `true`、双写 `0/0`、缩放 `1.2`、越界钳制 `1.4`、非法值拒绝 `false`、`__bmDmSetZone('stage')` 双键一致、非法弹幕区回 `band`、`autoVol` 写 `bm_autovol_v1=1`；`audit()` 正确列出加载期旧键 `legacy-only` 两项（`lyric_box_h=280`、`bm_ktv_audio_pref=auto`）；0 报错。
- **player.html 第 10 批外置 23 块**（备份 `player.html.bak_before_w89_split1_20261231`）：`bmAiPanelV2Js`、`bmW7SyncJs`、`bmUnifiedKaraCoreJs`、`bmKwRedoJs`、`bmW12LmJs`、`bmTempoScript`、`bmW1RateFsJs`、`bmInterW17Js`、`bmW9FtJs`、`bmLlmSwitchJs`、`bmPerfGuardJs`、`bmW9FxRestoreJs`、`bmW4CoverHideJs`、`bmW66AnimJs`、`bmMoodPlW60Js`、`bmLayoutFixV2Js`、`bmW2ToolbarJs`、`bmW19LyricAnimJs`、`bmMultiPControllerJs`、`bmKtvW18Js`、`bmS2Js`、`pmScopeListMgrJs`、`bmAutoVolW20Js`。累计 **308 块 → 309 个外置文件（203 CSS + 106 JS）**，`player.html` 2,402,115 字节（原 8,212,255，−71%），内联 `<script>` 105。
- 冒烟：309 个资源全部 200 加载、203 张外置样式表（4 张纯注释 0 规则与拆前一致）、106 个外置脚本、W73 面板可开、0 报错；`smoke_w88_fx.py` 复跑一致（三形态 `scale 1.107 / translate -2.4px 1.22px / glow 0.14`，环绕稳态 0 误触发，拍点 before 0/0.02 → peak 1 → 80ms 0.51）。
- **第三阶段路径统一第 5 步**：`asr_anchor.py`、`hardsub_region.py` → `paths.project_root()`；`voice_asr_short.py` → `paths.resource_root()`；`demand_inbox.py`（仅本地，公开包 `.gitignore`）、`perf_tasks.py`（`_get_psutil` 局部）、`bgm_rhythm_lyric.py`（`_get_lib_items_readonly` 局部）→ `paths.project_root()`/`resource_root()`（均带异常回退）；`tests/test_paths_unified.py` 新增 `test_w89_migrated_module_dirs_round5`，单测 11/11 PASS。
- **仍然保持：K 歌入口继续隐藏**，等「设置重做 + MV 按 v14/v15 拼装」全部做完并检验通过后再开放（用户 2026-12-31 决定）。

### 2026-12-31 W88 动次打次恢复 + 环绕拍点收紧 + 路径统一第 2 步
- **动次打次彻底修复**（根因两条）：① W21 节拍引擎的测试/注入钩子对象 `T` 丢失声明，`isPlaying()` 每帧抛 `ReferenceError` 被 try/catch 静默吞掉，整个引擎从不产出包络；② `onFrame()` 里唯一的封面写入行 `writeEnvelopeVisual(...)` 被 W46 注释停用。现补回 `T = {playing, analyserFn, energy}` 并恢复拍点写入：`scale`（拍点胀缩 ≤14%）+ `translate`（拍桌式 23~25Hz 衰减震颤 ≤3.4px）+ 独立辉光层 `opacity ≤0.14`，只写合成器属性、不写 `filter/box-shadow`、不新增 rAF/定时器/节点（辉光层沿用已有 `.bm60-beat-glow`）。纯封面 / 黑胶唱片 / CD 镜面统一生效（独立 `scale/translate` 与 `vinylspin` 的 `rotate` 并行合成，不盖唱片自转）。冒烟实测三形态均得到 `scale:1.107 / translate:-2.4px 1.22px / glow:0.14`，暂停/关闭后还原。
- **环绕拍点收紧（不再缓慢膨胀收缩）**：`fxShowStep` 兜底鼓点检测由「低频高于慢均线×1.22 每 250ms 触发」改为「正向突增 flux + 相对基线阈值 + 190ms 不应期」，包络衰减加快到 8.4/s（约 120ms），冲击波最多叠 3 个，拍间保持静止；`fxShowDrawCircle` 与 `drawRingOn` 通用环族按拍点包络短促外扩 14% / 10%，形成打点而非呼吸。暂停/无音频仍完全静止（沿用 W80 基线）。环绕律动无需另开开关即自动跟拍；开启「动次打次」后与封面共用同一拍点包络。
- 面板说明更新：W73 外观面板 L3 环绕与「动次打次」备注写明生效范围（纯封面/黑胶/CD）、强度含义与开启位置。
- 第三阶段路径统一第 2 步：`asr_watch.py`、`asr_worker.py`、`karaoke_pro_bridge.py`、`lyric_llm_subset.py`、`qianwen_web_bridge.py` 的 `__file__` 目录计算改走 `paths.project_root()` / `paths.resource_root()`（带异常回退）；`tests/test_paths_unified.py` 增加对应断言，全部单测 8/8 PASS。
- 第三阶段路径统一第 3 步：`ai_ability_api.py`、`capability_router_api.py`、`daily_job.py`、`model_auto_tier.py` 的 `_MOD_DIR`/`BASE` 改走 `paths.project_root()`，`skill_router.py`（skills 目录，只读资源）改走 `paths.resource_root()`（均带异常回退）；`tests/test_paths_unified.py` 新增 `test_w88_migrated_module_dirs_round3`，单测 9/9 PASS。
- 第三阶段路径统一第 4 步：`lyric_auto_policy.py`、`lyric_auto_prod.py`（含 2 处 `monitor_logs` 内联路径）、`lyric_engine_v2.py`、`lyric_llm_router.py`、`lyric_rule_opt.py`、`llm_lyric_bridge.py` 的 `_HERE`/`_PROD_DIR`/`_MOD_DIR` 改走 `paths.project_root()`；`tests/test_paths_unified.py` 新增 `test_w88_migrated_module_dirs_round4`，单测 10/10 PASS。
- 第三阶段 `player.html` 拆分第 1 步：`app.py` 新增静态路由 `/player_assets/<name>`（白名单 `*.js|*.css`、`no-store`、404 防穿越）；尾部带 Start/End 标记的独立 W 模块外置到 `static/player/`，`player.html` 以等序 `<link>`/`<script src>` 引回原 id；PyInstaller `datas` 同步加入 `static/player`。共分两批完成 **15 块 → 25 个文件（13 CSS + 12 JS）**：
  - 第一批 10 块 → 18 文件（8 CSS + 10 JS，约 76KB）：`w76KtvUi`、`w77KtvPanel`、`w79Fix`、`w35Perf`、`w38FxFix`、`w40FxFollow`、`w41Perf`、`w47UniColor`(W81)、`w49ColorPerf`、`w82PerfEnd`；
  - 第二批 5 块 → 7 文件（5 CSS + 2 JS）：`w74Quality`(css+js)、`w78MinHome`(css+js)、`w34SubFill`(css)、`w44NoBreath`(css)、`w50ScreenFix`(css)；
  - 第三批 8 块（无 Start/End 标记的尾部独立内联模块，顺序扫描真实 `<script>` 标签、跳过注释内假标签）→ 8 JS：`w72Fix3Js`、`w73AppearJs`、`w73ModelFixJs`、`w73PerfJs`、`w73InferJs`、`stageSceneJs`、`lyricMaskFixJs`、`w75PregenSyncJs`；
  - 第四批 16 块（中段独立模块）→ 16 JS：`bmW22FsCoverJs`、`bmCoverCardW22Js`、`bmW22StageNoScrollJs`、`bmStageGenreJs`、`bmStageAvoidJs`、`bmBgmRhythmBtnJs`、`bmW25FxFixJs`、`bmW26KtvJs`、`bmW26PerfJs`、`bmW27UiFixJs`、`bmW27FxSyncJs`、`bmD2MorePopJs`、`bmW29UiFixJs`、`bmW30BarCtrlJs`、`bmW41FxCoverDragJs`、`bmW44KtvLyricJs`；
  - 第五批 8 块（大块核心模块）→ 8 JS：`bmCoverFxW21Js`（1463 行）、`bmW24LyricScopeJs`、`bmW24StageAutoJs`（4018 行）、`bmCardsUiW24Js`（2905 行）、`bmKtvW24Js`（3896 行）、`bmW9ListsJs`（3031 行）、`bmW22SettingsJs`、`bmMonWorkJs`（2782 行）；
  - 第六批 10 块 → 10 JS：`bmW15eJs`、`bmPerfHwJs`、`bmFxcontrolW18Js`、`bmW8LcJs`、`bm16PlaybarCoverJs`、`bmW15DJs`、`bmBoardW22Js`、`bmMotionThemeJs`、`bmW14Js`、`bmAiTierW56Js`；
  - 第七批 12 块 → 12 JS：`bmW22LyricUiJs`、`bmAssistantJs`、`bmW1MpJs`、`bmW14sJs`、`bmPlayModesModule`、`bmW21AutoJs`、`bmUiBridgeJs`、`bmConsoleHomeJs`、`bmW16RenderBusJs`、`bmW14KJs`、`bmW10Js`、`bmW9CardJs`；
  - 第八批 16 块 → 16 JS：`bmW5MultiJs`、`bmW1AlphaJs`、`bmAiAbilityJs`、`bmSmartLyricJs`、`bmAi61Js`、`bmW19MlCnJs`、`bmGlVizModule`、`bmMonConsoleJs`、`bmMoodPlW54Js`、`bmW6WsJs`、`bmW2FxFixJs`、`bmW64PagerJs`、`bmFirstRunAiJs`、`bmW3KwJs`、`bmStageW19Js`、`bmLyricCoreScript`；
  - 第九批（CSS 整批）：内联 `<style id="...">` 190 块外置为 `static/player/<id>.css`（联合顺序扫描 script/style，script 体内不误判；无相对 `url()`、无 `@import`、无重复 id 才处理）。**7 个被 JS 动态消费 `textContent`/`cloneNode` 的样式块保持内联**：`bmFxcleanW41Css`、`bmFxcontrolW18Css`、`bmLyricServiceCss`、`bmLyricUnifiedCss`、`bmMonConsoleCss`、`bmW44KtvLyricCss`、`bmW62LyrColorCss`（K 歌独立窗/控制台窗要复制其 CSS 文本）；对应 3 个脚本 `bmLyricServiceJs`、`bmLyricUnifiedJs`、`bmW44KtvLyricJs` 也保持内联。
  - **累计 285 块 → 285 个文件（203 CSS + 82 JS）**，`player.html` 3048576 字节（原 8212255，−63%），内联 script 107、外置 script 82 / link 203。
  - 冒烟：203 张外置样式表规则解析正常（其中 4 张 `bmMonitorModalCss/bmStableLyricContentCss/bmW19LyricAnimCss/bmW38FxFixCss` 为纯注释 0 规则，与拆前一致）、82 个外置脚本全局就绪、W73 面板可开、0 报错；动效冒烟复跑一致（三形态 `scale 1.107 / translate -2.4px 1.22px / glow 0.14`，环绕拍点 before 0/0.02 → peak 1 → 80ms 0.51）；`/player_assets/..%2Fplayer.html`、`nope.js`、`sub/x.js` 均 404。
  - 回滚：`player.html.bak_before_w88_split_20261231` + `player.html.bak_before_w88_split2_20261231` + `app.py.bak_before_w88_split_20261231` + `build_exe.py.bak_before_w88_split_20261231`，或重跑 `extract_player_assets.py --revert`（第一批）/ `extract_player_assets_any.py --revert`（第三批）。
- 新增只读调试句柄 `window.__bmFxRing`（`step/state/waves/drawRing`，不建循环/定时器/节点），供离线冒烟读取环绕包络。

### 2026-12-31 W85 混剪歌词只留实唱原词 + 代码合并简化
- 长混剪新算法 `sung_excerpt`：以全片人声证据（优先本地已缓存全片 ASR，其次 B 站平台 AI 字幕，1s 级零 GPU 获取）锚定官方 LRC 原词，只输出真实唱到的行，支持副歌回跳重复唱段；不再输出名单与未唱句。
- 歌名错字纠正：歌名候选池 + 网易云歌词正文反搜双路并发建池，自动修正「弹窗→探窗」「赤怜→赤伶」等评论歌单错别字；候选池带内存缓存并随任务结束释放。
- 删除外推铺满 `extrapolate_lrc_lines` 与比例硬铺 `place_lines_proportional`（含全部调用与导出共 109+ 行），移除 survival 段的整首 `timed_shift` 硬平移与短探测 GPU ASR 错字兜底。
- 全片字幕证据读取修复：本地残缺 ASR 缓存（覆盖 <85% 时长）不再短路全片字幕；`_asr_read_cached` 在本地缓存不完整时回退拉取 B 站全片 AI 字幕作人声证据（文本仍只用官方 LRC）。
- 生产 survival 段统一合并入口 `_run_sung_excerpt_segment`：无可靠实唱匹配时本段留空封口（间奏不再被错填词）。
- 缓存/断点版本：`MODULE_VERSION` 升级为 `longmix-1.2-sungexcerpt`，旧版 survival 比例硬铺/外推缓存与 `.long_mix_state` 断点自动判为失效并触发重算。
- 模型开放同步：歌词选词模型从限制 1B/1.7B 放开至最高 35B，并允许用户显式指定模型优先介入（同步此前未入库的生产策略改动）。
- 第三阶段路径统一第 1 步：`paths.py` 新增 `project_root()` / `resource_root()`，迁移 `lyrics.py` / `danmaku.py` / `comments.py` / `lyric_archive.py` / `media_tier_policy.py` / `mashup_lyric.py` / `long_mix_lyric.py` 的目录解析；修复 `_prod_store_paths` 误调不存在的 `paths.get`。
- 新增离线测试 `tests/test_sung_excerpt.py`（实唱裁剪/副歌重复/名单过滤/候选消歧）与 `tests/test_paths_unified.py`（路径等价自检）；混剪回归 13/13 PASS。
- 实跑落盘验证：11 首古风 DJ 串烧由旧 151 句（含大量未唱原词）降为 126 句实唱原词；38 首超长串烧（10069s）由旧 1740 句降为 1356 句实唱原词，38/38 段全部对齐成功。

### 2026-12-31 W84
- 长混音用B站平台字幕作为演唱片段证据（不输出AI错字），8/11段精确对齐实际唱段、3段原词兜底，过滤制作名单/授权声明；BV1ReS7z2Ec8 151句 auto long_mix。

### 2026-12-31 W83
- 修复占位标题+简介斜杠歌单的串烧自动走 long_mix（BV1ReS7z2Ec8 11段157句），不再直接采用B站AI错字字幕；质量闸门对 long_mix 候选放行。

### 2026-12-31 近期歌词诊断
- 修复 B 站评论全角冒号时间轴解析（38首串烧歌名/切段错位），`timed_shift` 保留原词锚定精确段起点；38段1740句约20s。
- 简介「演唱：」作为人声证据，避免误判纯音乐；AI猫雷 I got 采用B站平台AI 98句。

### 2026-12-31 W52 收尾与最终交接
- 核实 W52 已全部落地：1B 提示词相对时长增强、Marlin 不替换默认、B站云字幕/本机全ASR面板选项可用、P6 云字幕↔本地全ASR自动切换；`test_asr_autoswitch.py` 9/9 PASS。
- 同步生产 W52 文件到公开包（player.html / lyric_orchestrator.py / lyric_asr_autoswitch.py / lyrics.py / mashup_lyric.py / w56_degrade_policy.py / long_mix_lyric.py / long_mix_api.py / skills/compact_prompt.py）。
- 新增 docs/HANDOVER.md 与 docs/LYRIC_PIPELINE.md：生产运行态、修改历程、歌词系统路由/实际效果、后续交接规则。

### 2026-12-30 W80
- 首页封面环绕（黑胶/CD/圆形封面）无音频时的正弦时间项呼吸膨胀收缩已彻底移除，改为静态基线；仅播放且有音频频谱时跟拍。

### 2026-12-30 遗留问题收尾
- 单曲翻唱保护避免误走 mashup；REMIX 少量噪声按 instrumental 处理；LRCLIB 两段查询精确 track/artist get；屏保歌词强制居中与 W50 屏保项核对完成。

### 2026-12-30 歌词生成迭代
- L2/重负载下手动 force+allow_local_asr 不再静默跳过本地 ASR/重打轴（w56_degrade_policy.py 手动放行）；AIZO 重新生成恢复 lrclib 68 句；详细记录见工作区 `lyric_recent_iter_20261230.md`。

### 2026-12-28 W79 小修复
- 首页封面卡按反馈删除「视频设置」按钮，只保留「屏保听歌」「桌面背景」两个入口（`#btnMv` 重新隐藏）。
- 首页歌词「字内填色」四种模式（主题高亮 / 情绪色反相 / 特定颜色 / 反色）补强样式与同步逻辑：`W79` 统一设置 `body[data-lyr-fill]`、`--bf-c`、透明字填充与进度裁切；切模式时清除旧手动色覆盖，四种模式均可实际生效。
- 大屏/屏保自动特效：`StageAuto.setPreset` / `applyPresetTo` 增加字段归一化守卫（封面样式、环绕/背景特效款式、舞台背景、歌词模式映射到实际支持值），避免错误值导致封面或特效不显示；实测 `immersive_ring` 正确映射到 vinyl 封面 + mc_ring 环绕。
- 交接规则：K 歌界面未修好期间禁止新建任何 K 歌 UI 实例，只能复用已有组件（详见工作区交接文档与仓库 docs/STATUS.md）。


- 隐私修复：已撤下所有含个人信息/浏览器标签/账号 ID 的生产端截图，并重写最近两次提交历史；后续截图必须自截并打码账号 ID。


### 2026-12-28 长混音修复 + 4K 截图
- 修复 38 首 / 10069 秒超长歌单（BV1CGZxBpEpX）未正确拼接的问题：
  - `LongMixScheduler._init_survival_plan`：有序歌单且已有全片缓存 ASR 时，不再把 ASR frontier 当作已切段进度，改为从 0 按 38 个歌名规划 38 段，再用缓存 ASR 对齐。
  - 拒绝旧版 survival「3 行降级完成缓存」复用（`_adopt_cached` 与 `_lm_cache_done` 增加长时长极低行数保护），`MODULE_VERSION` 升至 `longmix-1.1`。
  - 清理歌名中的 `mm:ss`/`mm：ss` 时间戳前缀再取词；实测由 1 段 3 句恢复为 38 段 1689 句，约 20 秒完成。
- 生产端截图已全部撤下（此前含个人信息/浏览器标签，不再上传）。


- 修复 W78 全隐藏 `now-actions` 子项时误隐藏 `#btnMv` 的回归：封面卡恢复第三键「视频设置」（打开 MV 小窗/画质/选集入口），保留「屏保听歌」「桌面背景」，K 歌入口仍隐藏。

### 2026-12-28 补充：首页极简入口修复 + 图文指南 + 打包
- 修复首页 W78 极简规则被旧高优先级样式覆盖的问题，封面卡真实只显示「屏保听歌 / 桌面背景」两个按钮；备份 `player.html.bak_before_w78_fix_20261228`。
- 用干净无登录浏览器截取生产端首页、歌词内容生成、外观面板截图，新增 `docs/FEATURES.md` 图文功能指南并在 README 展示。
- 增加 `pyproject.toml` 包元数据，生成源码归档随 Release v0.10 上传。

### 结构重整（第一阶段）
- 新增 `bili_music/` 核心包目录，按 `lyrics / asr / media / platform / server` 分域迁移 31 个安全模块（不依赖 `__file__`、动态导入或 CLI 直接执行）。
- 根目录保留同名兼容 shim，旧 `import xxx` 与生产入口完全兼容；已通过编译、自检与主要模块导入测试，并同步应用到生产目录（备份见工作区 `refactor_backup_20261228`）。
- 依赖 `__file__` 的路径敏感模块、CLI 脚本和超大历史模块暂留根目录，避免破坏运行路径与命令行用法。

## v0.10 — 2026-12-28（第一轮公开最小包）

### 新增

- 首次开源发布 **bili_music 最小包**：首页前端 `player.html`、桌面壁纸页 `wallpaper_live.html`、本地服务入口 `app.py` 及 99 个核心 Python 模块。
- 开源**自动歌词生成与字幕对齐核心**：
  - 多源歌词候选检索与排序；
  - 基于 ASR 读音/文本相似度的强制对齐与时间重估；
  - 本地 / 在线大模型选词、选行与对齐流程（新 Skill 作为可选路径，不默认替换旧主链）；
  - 质量档位与回退策略（日常听歌轻量快速；K 歌/展示场景严格对齐）；
  - 长混音、串烧、拼接歌曲的歌词任务编排；
  - 候选版本一致性检查、漏行修复、截断缓存刷新建议与文本修复等旁路增强；
  - LRCLIB 精确查询（`/api/get`，带时长匹配），并新增 [AMLL TTML DB](https://github.com/amll-dev/amll-ttml-db) 可选只读客户端。
- 强制 AI 歌词流程改为人声分离**可选**（默认跳过分离，直接 ASR），减少无谓耗时；候选无时间轴时增加基于 ASR 的 fallback 时间草案，避免 `timemap_mismatch`。
- 首页封面卡精简：**当前 K 歌界面不可用，首页 K 歌相关入口已屏蔽**；封面卡主按钮精简为「屏保听歌」「桌面背景」两个，歌词生成入口保留。
- 首页背景视频播放状态与音频播放/暂停同步；不再在音频暂停时让背景视频静音自播（原行为改为实验开关，默认关闭）。
- 添加完整 README、架构说明、歌词来源与引用说明、维护计划和贡献指南。

### 已知问题 / 暂未开放

- 新版 K 歌界面（真实全屏宿主歌词、译文/注音、毛玻璃与特效面板）仍在重做中，因此首页暂不开放 K 歌入口；后端相关代码保留在仓库中。
- 新 Skill 歌词对齐流程在 15 道高难度题上仍低于旧流程的可用率，因此默认不启用替换，只作为开关实验能力保留。
- 混剪/长音频与无歌词源的冷门翻唱仍可能出现漏句、错版本；瓶颈通常在候选歌词内容与音源版本一致性。
- 模型权重、FFmpeg、本地大模型运行时需用户自行准备；本仓库不包含任何模型文件、音视频、歌词缓存或用户登录 Cookie。
- 当前仓库是第一轮最小公开包，尚未提供一键安装包；截图将在后续版本补充。

### 许可

- 自有代码采用 MIT License；第三方依赖、歌词数据与模型分别遵循各自许可，仓库不打包第三方内容。
