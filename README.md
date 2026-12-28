# bili_music

> 把 B 站变成你的在线音乐库和舞台：一个电脑端在线 B 站音乐播放器，带**本地 / 在线大模型自动歌词与字幕对齐**，还能把歌词和画面铺成桌面背景或全屏屏保。

**一句话定位**：不是再做一个音乐曲库，而是给 B 站海量的音乐视频、二创、翻唱、混剪、现场和 Live 做一个更顺手的播放与歌词接口。

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20CPU%20friendly-lightgrey)

> 当前仓库是 **v0.10 第一轮公开最小包**：包含首页前端、歌词生成/对齐核心模块和运行所需的主要后端源码；不包含用户 Cookie、个人歌单、模型权重、缓存与任何音视频内容。详细状态见 [CHANGELOG.md](CHANGELOG.md) 与 [docs/STATUS.md](docs/STATUS.md)。


![首页概览](docs/screenshots/home.jpg)

*当前 v0.10 首页（封面卡精简为「屏保听歌 / 桌面背景」；K 歌入口重做中暂时屏蔽）。更多图文说明见 [docs/FEATURES.md](docs/FEATURES.md)。*

| 自动歌词与字幕生成 | 外观与布局面板 |
|---|---|
| ![歌词内容生成](docs/screenshots/lyrics.jpg) | ![外观面板](docs/screenshots/panel.jpg) |

---

## 为什么做这个项目

起因很朴素：我主要在 B 站听歌，但 B 站本身并不是按“音乐播放器”设计的。

- **B 站听歌不好用**：收藏夹有 **1000 首上限**，想多存一些喜欢的歌就会被限制；播放列表、随机播放、循环、切歌、歌词、历史记录这些基础体验也不像一个专门的音乐播放器。
- **一般音乐软件没有 B 站的丰富画面**：B 站有大量普通音乐平台没有的现场、翻唱、二创、MAD/GMV、DJ 版、混剪和长串烧；但这些视频往往没有歌词，或歌词对不上、缺句、错版本。
- **K 歌和看歌词的体验很割裂**：想跟着字幕唱，需要能对齐到演唱时间轴的歌词；普通歌词源对翻唱、剪辑版、长混音基本无能为力。

所以想做的是一个**电脑端在线 B 站音乐播放器**：

1. 用本地歌单管理 B 站音乐视频，不受收藏夹 1000 首限制；
2. 提供接近普通音乐播放器的播放、随机、循环、历史、搜索、自动续播等基础能力；
3. 额外接入**本地或在线大模型 + ASR 强制对齐**，自动为 B 站视频生成可跟唱、可展示的高质量字幕；
4. 画面可以直接当**电脑桌面动态壁纸**或**全屏屏保**播放，把 B 站视频当作桌面背景能力来用；
5. 本质上是**更便捷使用 B 站视频能力的一个接口**：听歌、看歌词、K 歌、桌面/屏保都是同一套视频与字幕能力的出口。

---

## 当前能做什么

### 音乐播放与曲库

- 本地音乐库与歌单管理（数据保存在本机，不上传第三方）。
- 随机播放、顺序播放、循环、自动续播、最近播放、当前队列。
- 搜索 B 站音乐视频并加入本地歌单，绕开 B 站收藏夹的 1000 首上限。
- 在线 MV 画面播放；视频画面与音频播放状态同步。

### 自动歌词与字幕生成（本仓库的开源核心）

这是项目最重要的差异点，也是本次开源的主要内容：

- **多源歌词候选**：接入公开可用的歌词检索源并按版本/时长/标题/歌手综合排序；已调研并适配 [LRCLIB](https://lrclib.net/) 的精确 `/api/get` 查询，并预留 [AMLL TTML DB](https://github.com/amll-dev/amll-ttml-db) 作为可选补充来源（默认关闭，开关 `BM_AMLL=1`）。
- **ASR 强制对齐**：对没有时间轴或时间轴不可信的歌词，先做语音识别，再用读音/文本相似度做单调对齐与时间重估；纯 CPU 也能跑。
- **大模型选词与对齐**：支持小参数本地模型和在线 API，按任务难度选择模型/档位；模型只负责“选对歌词、选对行、处理改版/翻唱/缺句/多唱/改序”等判断，时间轴由确定性步骤和 ASR 证据兜底。
- **质量档位与回退**：日常听歌走轻量快速路径；K 歌/展示场景才启用更严格的对齐；失败自动回退到旧流程或缓存结果，避免“大模型猜错导致整首不可用”。
- **长音频/长混音**：针对长混音、串烧、歌曲拼接提供分段与任务编排模块。
- **版本与文本修复**：候选版本一致性检查、漏行修复、截断缓存刷新建议、文本归一化等旁路增强（默认不改变旧输出，可按开关启用）。
- **输出可控**：支持纯文本、逐行时间轴、双语/注音等展示形式；字幕可关闭，适合日常听歌、K 歌、屏保/桌面背景等不同场景。

相关源码入口：

| 模块 | 作用 |
|---|---|
| [lyrics.py](lyrics.py) | 歌词获取、缓存、多源候选与歌词主流程 |
| [lyric_orchestrator.py](lyric_orchestrator.py) | 歌词任务总编排 |
| [lyric_asr_align.py](lyric_asr_align.py) | 基于 ASR 的读音/文本强制对齐与时间重估 |
| [lyric_segment_match.py](lyric_segment_match.py) | 分段窗口匹配与大模型结果解析/防护 |
| [lyric_new_skill.py](lyric_new_skill.py) | 新 Skill 对齐流程（默认不替换旧主链，可回退） |
| [force_ai_engine.py](force_ai_engine.py) | 强制 AI 全流程（人声分离可选，默认跳过） |
| [lyric_text_fix.py](lyric_text_fix.py) | 候选重排、版本一致性、漏行修复等旁路修复 |
| [lyric_align_refine.py](lyric_align_refine.py) | 对齐结果时间轴二次重估 |
| [lyric_amll.py](lyric_amll.py) | AMLL TTML DB 只读客户端（可选歌词源） |
| [smart_lyric.py](smart_lyric.py) | 传统智能歌词匹配与处理 |
| [long_mix_lyric.py](long_mix_lyric.py) / [mashup_lyric.py](mashup_lyric.py) | 长混音/串烧/拼接歌曲歌词 |

### 首页、屏保与桌面背景

- 首页播放卡片、歌词栏、队列与外观控制面板。
- `屏保听歌`：全屏舞台，封面/画面 + 律动特效 + 同步歌词，无操作可自动进入休息屏保。
- `桌面背景`：通过后端把当前屏保/舞台画面铺到 Windows 桌面图标下层（WorkerW 动态壁纸），鼠标点击可穿透。
- 说明：**K 歌界面目前仍在重做中**，为避免首页出现不可用入口，当前首页封面卡精简为 `屏保听歌` 与 `桌面背景` 两个主按钮；K 歌相关旧代码保留在仓库中但入口暂时屏蔽，歌词生成入口不受影响。

---

## 快速开始

> 需要 Windows + Python 3.10+ 和 FFmpeg（用于音频/视频处理）。纯 CPU 可运行；本地大模型和 ASR 模型权重需单独下载，不会随仓库分发。

```bash
git clone <your-repo-url> bili_music
cd bili_music
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# 在项目根目录创建仅属于你自己的 cookie.txt（该文件已被 .gitignore 排除）
# 内容放你自己的 B 站登录 Cookie，登录态用于访问你有权限观看的视频与接口。

python app.py
# 浏览器打开 http://127.0.0.1:8766/
```

详细说明：

- 不要在 Issue、日志或提交里贴出你的 Cookie、账号信息或任何密钥。
- 本项目不内置任何账号、Cookie、API Key、模型权重或受版权保护的音视频内容。
- 视频可播放范围、清晰度与账号权限以 B 站对你账号的授权为准；请仅用于个人学习与合法访问的内容。
- 大模型/语音模型权重与本机路径通过设置或环境变量配置，详见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

---

## 仓库结构

```text
bili_music/
├─ player.html              # 首页 / 播放器 / 歌词 / 屏保 / 外观面板前端
├─ wallpaper_live.html      # 桌面动态壁纸窗口
├─ app.py                   # 本地 HTTP 服务入口与播放/媒体接口
├─ bili_music/              # 核心包（第一阶段结构重整）
│  ├─ lyrics/               # 歌词生成/对齐/修复/长任务模块
│  ├─ asr/                  # 语音识别与音乐识别支持
│  ├─ media/                # 搜索、播放记录、壁纸等媒体能力
│  ├─ platform/             # 硬件检测、便携包、监控等平台能力
│  └─ server/               # 服务与 API 模块
├─ *.py                     # 仍留在根目录的入口/重模块 + 兼容 shim
├─ docs/                    # 架构、歌词来源、维护计划、状态说明
├─ tests/                   # 离线自检
├─ requirements.txt
├─ CHANGELOG.md             # 版本更新日志
├─ LICENSE                  # MIT
└─ .gitignore               # 排除 Cookie、密钥、缓存、模型、音频与个人数据
```

> 说明：第一阶段先把不依赖 `__file__`、动态导入且不会被作为脚本直接执行的 31 个模块移入 `bili_music/<domain>/`，根目录保留同名兼容 shim，旧 `import xxx` 写法保持不变；依赖 `__file__` 的路径敏感模块、CLI 入口与超大历史模块暂留根目录，后续按依赖图逐步迁移。完整拆分仍在进行中。

完整模块关系见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，歌词来源与引用见 [docs/SOURCES_AND_REFERENCES.md](docs/SOURCES_AND_REFERENCES.md)。

---

## 设计与隐私原则

1. **本地优先**：歌单、缓存、配置、Cookie 留在用户本机；仓库不包含任何个人数据。
2. **大模型只做它擅长的判断**：不把整首歌的时间轴完全交给模型“自由发挥”；确定性对齐 + ASR 证据 + 可回退是底线。
3. **低配可用、游戏不抢资源**：核心播放与纯 CPU 歌词路径不依赖高端显卡；后台/游戏场景支持自动降级和轻量模式。
4. **不伪装成官方**：本项目是个人开源项目，与哔哩哔哩及其关联公司无任何隶属、合作或背书关系；也不分发歌词、视频或模型内容。
5. **可回滚**：新流程通过开关与旧流程隔离，默认策略以稳定可用为先。

---

## 截图

当前版本首页封面卡已精简为“屏保听歌 / 桌面背景”两个主要入口，K 歌界面重做中。首轮截图将在下一次更新补充到 `docs/screenshots/`。

如需参与截图贡献：请使用无个人信息的测试歌单，确认画面中不含 Cookie、账号 ID、私人歌名或其他隐私信息。

---

## 图文功能指南

- [功能指南（带截图）](docs/FEATURES.md)：首页、自动歌词与字幕生成、外观面板、屏保听歌、桌面背景、歌词流程。

## 路线图

- [ ] 完成 K 歌界面真实宿主适配（歌词/译文/注音、毛玻璃与特效面板），达标后再恢复首页入口。
- [ ] 补齐完整安装脚本、模型下载说明与无模型纯播放模式。
- [ ] 开放 AMLL / LRCLIB 歌词源适配的单元测试夹具与离线样例。
- [ ] 增加长混音/串烧评测集与可视化报告。
- [ ] 补充首页与全屏舞台截图、演示 GIF（首页/歌词生成/外观面板已补，屏保与桌面背景截图待补）。
- [ ] 持续清理旧版兼容代码，补全英文 README。

更细的维护与更新节奏见 [docs/MAINTENANCE_PLAN.md](docs/MAINTENANCE_PLAN.md)。

---

## 参考与引用

本项目站在许多开放标准与开源项目之上，仅列出实际使用/调研参考的来源，**仓库不打包任何第三方数据或模型权重**：

- [LRCLIB](https://lrclib.net/)：开放歌词 API，支持曲目标题/歌手/时长精确查询（本项目使用其公开接口，并增加精确匹配）。
- [AMLL TTML DB](https://github.com/amll-dev/amll-ttml-db)：由 Apple Music Like Lyrics 社区维护的逐词/逐行歌词数据库（CC0-1.0），本项目提供可选只读客户端。
- [faster-whisper](https://github.com/SYSTRAN/faster-whisper)：本地 ASR 推理支持之一。
- [ONNX Runtime](https://onnxruntime.ai/)：本地模型/分离/推理运行时。
- [FFmpeg](https://ffmpeg.org/)：音视频解码与音频提取。
- [pypinyin](https://github.com/mozillazg/python-pinyin) / [pykakasi](https://github.com/hiroyuki-komatsu/pykakasi)：中文/日文读音与注音支持。
- [Qwen 系列模型](https://github.com/QwenLM/Qwen)：本地大模型选词/对齐的推荐模型族（权重不随仓库分发）。
- B 站（bilibili.com）：播放内容与用户授权访问来源；本项目为非官方客户端，不隶属于哔哩哔哩。

> 关于歌词源调研结论、许可与不推荐的来源，见 [docs/SOURCES_AND_REFERENCES.md](docs/SOURCES_AND_REFERENCES.md)。

---

## 许可

本项目自有代码采用 [MIT License](LICENSE)。第三方依赖、模型与歌词数据分别遵循其各自许可；使用本项目访问任何内容前请确认你拥有相应权限。

---

## 联系与贡献

- 欢迎通过 Issue 反馈“某首歌歌词对不上”的具体案例；请附：视频 BV 号/链接、期望歌词版本、实际输出摘要（**不要附 Cookie**）。
- 欢迎 PR 改进歌词源适配、对齐算法、低配性能与文档；提交前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。
