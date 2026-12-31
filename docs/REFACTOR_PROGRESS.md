# 结构重整进度（2026-12-31）

## 已完成
- 第一阶段（生产 + 公开包）：`bili_music/{lyrics,asr,media,platform,server}/` 核心包，安全模块迁入；根目录保留同名兼容 shim（`sys.modules` 别名）保证旧 import 与运行不破坏。
- 第二阶段（公开包）：构建/发布脚本集中到 `tools/`（`build_exe.py`、`pack_release.py`）；W52 提示词快照放 `skills/compact_prompt.py`；文档集中 `docs/`。
- 生产/公开包同步：W52 自动切换、全角时间轴 38 首修复、长混音 timed_shift、人声简介保护、W79/W80 修复均已入仓库。

## 为什么剩余模块暂留根目录
- 剩余 60+ 个顶层模块依赖 `os.path.dirname(__file__)` 计算项目根/缓存/模型/脚本路径，或包含命令行 `__main__` / 动态 import。
- 直接搬入子包会让 `__file__` 深度变化，导致数据路径、`player.html`、模型目录或 CLI 入口失效；不能为了目录好看冒险破坏生产。
- 下一步正确做法：先抽取统一 `paths.project_root()`/`resource_root()`，逐个替换 `__file__` 路径计算并加回归测试，再迁入对应域包，最后删除根 shim。

## 第三阶段（待做，按风险从低到高）
1. `paths.py` 提供统一 BASE 解析，先迁移工具类/路径敏感模块（每次 3–5 个 + import 冒烟 + 生产/公开包同步）。
2. 将 `app.py` 入口改为薄启动器，路由/媒体/歌词 API 分模块。
3. `player.html` 拆分（骨架 + CSS/JS 分域），先建立可回滚的构建/加载方式，清掉重复 W 块。
4. 清理重复歌词路由/旧实验模块（先依赖图 + 回退开关，不直接删）。
