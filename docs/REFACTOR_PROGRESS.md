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
4. 清理重复歌词路由/旧实验模块（先依赖图 + 回退开关，不直接删）。
