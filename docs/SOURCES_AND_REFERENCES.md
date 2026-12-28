# 歌词来源、引用与开源项目说明

本项目只分发自有代码与文档，**不打包**第三方歌词数据、音视频内容、模型权重或 API Key。以下列出已使用或调研参考的来源及许可/使用注意。

## 歌词数据来源

| 来源 | 地址 | 许可 / 状态 | 本项目用途 |
|---|---|---|---|
| LRCLIB | https://lrclib.net/ | 开放歌词 API，使用需遵守其站点条款 | 主要开放歌词源；增加 `/api/get` 带曲名/歌手/时长精确查询 |
| AMLL TTML DB | https://github.com/amll-dev/amll-ttml-db | CC0-1.0，社区维护，每日更新 | 可选补充源（`BM_AMLL=1`）；按网易云/QQ 音乐 ID 精确获取 `.lrc/.ttml`，只读、限流、可关闭 |
| 网易云/QQ/酷狗/咪咕等公开检索接口 | 各平台公开页面/接口 | 各自平台条款；不随仓库分发数据 | 现有歌词候选检索适配；用户需自行确认使用权限 |

### 关于 AMLL 的调研结论

- AMLL TTML DB 数据质量高、逐词/逐行时间轴完整，适合 K 歌与展示场景；但覆盖范围依赖其收录的网易云/QQ 音乐曲目 ID，不能覆盖所有 B 站翻唱/混剪。
- 本项目客户端只做只读拉取：超时上限短、本地 LRU 缓存、注入式请求函数便于测试；只作为候选补位，不替代原有歌词源。
- 公共 Hub 有请求频率限制，因此默认关闭，避免给公共镜像带来压力。

### 不建议 / 未采用的来源

- 需要付费 Key 或条款不明确的商业歌词 API（Musixmatch、Genius 等）；
- 纯文本无时间轴歌词源（仅可作兜底文本，不能直接用于 K 歌）；
- 已停服或长期不稳定的接口；
- 抓取站点/破解接口/归档仓库等不稳定且可能有合规风险的方式。

## 开源项目与工具

- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) — 本地语音识别推理。
- [ONNX Runtime](https://onnxruntime.ai/) — 本地模型与分离模型推理运行时。
- [FFmpeg](https://ffmpeg.org/) — 音视频解码、转码与音频提取。
- [pypinyin](https://github.com/mozillazg/python-pinyin) — 中文拼音与注音。
- [pykakasi](https://github.com/hiroyuki-komatsu/pykakasi) — 日文读音转换。
- [Qwen 系列模型](https://github.com/QwenLM/Qwen) — 推荐用于本地选词/对齐的模型族（权重需另行下载，不在本仓库）。
- [Python](https://www.python.org/) 标准库 — 本地 HTTP 服务、任务与缓存基础。

## 平台与免责声明

- 哔哩哔哩（bilibili.com）是视频内容与账号授权来源；本项目是**非官方个人开源项目**，与哔哩哔哩及其关联公司无隶属、合作或背书关系。
- 本项目不提供任何绕过付费/权限的能力，也不分发受版权保护的视频、音频或歌词；请仅用于你有权访问与个人学习的内容，并遵守所在地法律与平台条款。
