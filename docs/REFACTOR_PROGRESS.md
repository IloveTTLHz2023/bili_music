# 结构重整进度（2026-12-31）

## 已完成
- 第一阶段（生产 + 公开包）：`bili_music/{lyrics,asr,media,platform,server}/` 核心包，安全模块迁入；根目录保留同名兼容 shim（`sys.modules` 别名）保证旧 import 与运行不破坏。
- 第二阶段（公开包）：构建/发布脚本集中到 `tools/`（`build_exe.py`、`pack_release.py`）；W52 提示词快照放 `skills/compact_prompt.py`；文档集中 `docs/`。
- 生产/公开包同步：W52 自动切换、全角时间轴 38 首修复、长混音 timed_shift、人声简介保护、W79/W80 修复均已入仓库。

## 为什么剩余模块暂留根目录
- 剩余 60+ 个顶层模块依赖 `os.path.dirname(__file__)` 计算项目根/缓存/模型/脚本路径，或包含命令行 `__main__` / 动态 import。
- 直接搬入子包会让 `__file__` 深度变化，导致数据路径、`player.html`、模型目录或 CLI 入口失效；不能为了目录好看冒险破坏生产。
- 下一步正确做法：先抽取统一 `paths.project_root()`/`resource_root()`，逐个替换 `__file__` 路径计算并加回归测试，再迁入对应域包，最后删除根 shim。

## 第三阶段（进行中，按风险从低到高）
1. `paths.py` 提供统一 BASE 解析，先迁移工具类/路径敏感模块（每次 3–5 个 + import 冒烟 + 生产/公开包同步）。
   - **第 1 小步已完成（2026-12-31 W85）**：`paths.py` 新增 `project_root()`（程序根，替代手写 `__file__` 根计算）与 `resource_root()`（只读资源根，替代 `RESOURCE_DIR if IS_FROZEN else SOURCE_DIR`）；迁移 `lyrics.py`、`danmaku.py`、`comments.py`、`lyric_archive.py`、`media_tier_policy.py`、`mashup_lyric.py`、`long_mix_lyric.py` 共 7 个模块的目录解析，保留异常回退原路径；新增 `tests/test_paths_unified.py` 验证源码布局下新旧路径逐字节一致（含 `_prod_store_paths` 由失效的 `paths.get` 改为 `paths.root_dir()/.long_mix_state`）。
   - **第 2 小步已完成（2026-12-31 W88）**：迁移 `asr_watch.py`、`asr_worker.py`、`karaoke_pro_bridge.py`、`lyric_llm_subset.py`、`qianwen_web_bridge.py` 共 5 个模块（`project_root()` 用于可写/配置目录，`resource_root()` 用于模型/运行库/脚本等只读资源；均带 `try/except` 回退原 `os.path.dirname(os.path.abspath(__file__))`）；`tests/test_paths_unified.py` 新增 `test_w88_migrated_module_dirs`（8/8 PASS）；5 模块 import 冒烟通过。
   - 下一小步候选：继续把其余 `BASE = os.path.dirname(os.path.abspath(__file__))` 的手写常量迁到 `paths.project_root()` / `paths.resource_root()`，每次 3–5 个并跑离线测试。
   - 同轮程序合并简化：长混剪生产 survival 段统一收敛到 `_run_sung_excerpt_segment`，物理删除 `place_lines_proportional` 与 `extrapolate_lrc_lines` 共 109 行及全部兜底调用，清理 survival 残留 `extrap` 死分支；生产分支在证据不足或未过实唱置信核验时直接留空封口，去掉旧兜底中的短探测 GPU ASR 触发。
2. 将 `app.py` 入口改为薄启动器，路由/媒体/歌词 API 分模块。
3. `player.html` 拆分（骨架 + CSS/JS 分域），先建立可回滚的构建/加载方式，清掉重复 W 块。
   - **第 1 小步已完成（2026-12-31 W88）**：`app.py` 新增只读静态路由 `GET /player_assets/<name>`（仅白名单文件名 `*.js|*.css`，`paths.resource_path('static/player/...')` 读取，`Cache-Control: no-store`，目录穿越/不存在一律 404）；`static/player/` 共外置 39 个自包含模块 → 49 个文件（13 CSS + 36 JS）：
     - 第一批 10 块（带 Start/End 标记）→ 18 文件（8 CSS + 10 JS，约 76KB）：`w76KtvUi`、`w77KtvPanel`、`w79Fix`、`w35Perf`、`w38FxFix`、`w40FxFollow`、`w41Perf`、`w47UniColor`(W81)、`w49ColorPerf`、`w82PerfEnd`；
     - 第二批 5 块（带标记）→ 7 文件（5 CSS + 2 JS）：`w74Quality`(css+js)、`w78MinHome`(css+js)、`w34SubFill`(css)、`w44NoBreath`(css)、`w50ScreenFix`(css)；
     - 第三批 8 块（无标记的尾部独立 `<script id=...>`，顺序扫描真实标签跳过注释内假标签）→ 8 JS：`w72Fix3Js`、`w73AppearJs`、`w73ModelFixJs`、`w73PerfJs`、`w73InferJs`、`stageSceneJs`、`lyricMaskFixJs`、`w75PregenSyncJs`；
     - 第四批 16 块（中段独立模块）→ 16 JS：`bmW22FsCoverJs`、`bmCoverCardW22Js`、`bmW22StageNoScrollJs`、`bmStageGenreJs`、`bmStageAvoidJs`、`bmBgmRhythmBtnJs`、`bmW25FxFixJs`、`bmW26KtvJs`、`bmW26PerfJs`、`bmW27UiFixJs`、`bmW27FxSyncJs`、`bmD2MorePopJs`、`bmW29UiFixJs`、`bmW30BarCtrlJs`、`bmW41FxCoverDragJs`、`bmW44KtvLyricJs`。
     - `player.html` 原地替换为等序 `<link id=... href=/player_assets/x.css>` / `<script id=... src=/player_assets/x.js>`（保留原 id 与文档顺序；此时 7752720 字节、内联 script 153、外置 script 36 / link 13）。`build_exe.py` 的 PyInstaller `datas` 增加 `('static/player','static/player')`（公开包对应 `tools/build_exe.py`）。回滚：`player.html.bak_before_w88_split_20261231` / `player.html.bak_before_w88_split2_20261231` / `player.html.bak_before_w88_split3_20261231` + `app.py/build_exe.py.bak_before_w88_split_20261231`，或重跑 `extract_player_assets.py --revert`（第一批）/ `extract_player_assets_any.py --revert`（第三、四批）。CDP 冒烟：49 个资源全部 200 加载、13 张外置样式表规则解析正常、36 个外置脚本全局标记就绪、W73 面板可开、页面 0 报错。
   - 下一小步候选：继续把剩余 153 个内联 `<script>` 中较大的自包含块（`bmKtvW24Js` 3895 行、`bmW24StageAutoJs` 4017 行、`bmCardsUiW24Js` 2904 行、`bmMonWorkJs` 2781 行、`bmW9ListsJs` 3030 行、`bmW22SettingsJs` 1924 行等）按同样方式逐批外置（先 4–8 块，`node --check` + CDP 冒烟 + 备份）；内联 `<style id=...>` 块（`w73InferCss` 等）随后同样处理。
4. 清理重复歌词路由/旧实验模块（先依赖图 + 回退开关，不直接删）。
