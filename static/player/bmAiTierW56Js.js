
/* ===== W56-E · AI 档位 / 预算（4 主档简化层 + 自动推荐 + 网关 + 高级插件层；自包含 IIFE，幂等 window.__bmAiTierW56）=====
 * 兼容：只往 __bmAiAbility.group.subs 的 rec 页签最前插入区块（ai-tier-00 → ai-tier）；不改 W47/W48/千问/W54 任何条目与事件；
 * 事件只处理 [data-aiab-item="ai-tier"] 内的 [data-w56t-act]/[data-w56t-seg]/[data-w56t-range]，不拦截原按钮。
 * 数据源：GET /api/hardware、/api/models/catalog、/api/models/status（W56-A 契约）→ 不可用降级 GET /api/ai_ability/status.ai_tier；
 *         POST /api/ai_ability/prefs（ai_tier / ai_tier_model / ai_plugins）、POST /api/ai/route（路由决策，失败忽略）、
 *         POST /api/ai_ability/model_action {ensure|deploy|test} / deploy_recommended / /api/assistant/ensure_provider。
 * 测试钩子：window.__bmAiTierW56.html / api（纯函数：契约→plan、可达/锁定、滑条夹取、保存载荷、插件开关）。 */
(function(){
  'use strict';
  if (window.__bmAiTierW56 && window.__bmAiTierW56.ver) return;
  var VER = 'w56-tierv1.0';
  if (window.__BM_W56_TIER_UI === false || window.__BM_W56_TIER_UI === 0 || window.__BM_W56_TIER_UI === '0' || window.__BM_W56_TIER_UI === 'false') return;   // 回滚开关：置 false/0 时不注入本块
  var A = window.__bmAiAbility;
  if (!A || !A.group || !A.group.subs) return;
  var G = A.group;
  var ITEM_U = 'ai-tier';
  var SEC_ID = 'ai-tier-00';
  var LS_KEY = 'bm_ai_tier_w56_v1';
  var GATEWAY_CMD = 'python D:\\AI\\ctl\\ai_ctl.py start';
  var TIER_IDS = ['t0', 't1', 't2', 't3'];

  /* ---------------- 内嵌元数据（与后端 W56_TIERS / W56_PLUGINS / W56_LEGACY8 对齐；契约 catalog 数值可覆盖） ---------------- */
  var META = {
    t0: {
      no: 0, name: '极低配', short: '极低配', title: '极低配 · 只读兜底', defaultVariant: '0.8b', autoRamGb: 16,
      variants: {
        '0.8b': { model_id: 'local_qwen35_0_8b', name: 'Qwen3.5-0.8B', params: '0.8B', quant: 'Q4_K_M', file: 'Qwen3.5-0.8B-Q4_K_M.gguf', size_gb: 0.5, port: 18201, context: 8192, license: 'Apache-2.0', weights_gb: 0.5, kv_gb: 0.3, runtime_gb: 0.3, app_reserve_gb: 1.2, concurrency_gb: 0.3, disk_gb: 0.55, min_avail_ram_gb: 2.6, rec_ram_gb: 8, min_free_vram_gb: 0.9, min_threads: 1, min_total_ram_gb: 4, gpu_only: false, gateway: false, backend: ['cuda', 'vulkan', 'cpu'], speed: '≈0.23s/首（端到端 0.42s）', source_label: '本地 llama-server', role: '8GB 机默认：只读问答 / 简单路由 / 兜底；0.8B 不用于找词', repo: 'unsloth/Qwen3.5-0.8B-GGUF', url: 'https://hf-mirror.com/unsloth/Qwen3.5-0.8B-GGUF/resolve/main/Qwen3.5-0.8B-Q4_K_M.gguf', sha256: 'bd258782e35f7f45', bytes: 532517120 },
        '2b': { model_id: 'local_qwen35_2b', name: 'Qwen3.5-2B', params: '~2B', quant: 'Q4_K_M', file: 'Qwen3.5-2B-Q4_K_M.gguf', size_gb: 1.2, port: 18103, context: 16384, license: 'Apache-2.0', weights_gb: 1.2, kv_gb: 0.5, runtime_gb: 0.5, app_reserve_gb: 1.5, concurrency_gb: 0.3, disk_gb: 1.3, min_avail_ram_gb: 4.0, rec_ram_gb: 16, min_free_vram_gb: 2.0, min_threads: 2, min_total_ram_gb: 6, gpu_only: false, gateway: false, backend: ['cuda', 'vulkan', 'cpu'], speed: '≈0.32s/首（GPU）/ 3–10s/首（纯 CPU）', source_label: '本地 llama-server', role: '16GB 机默认：轻量控制台 / 字幕歌词轻任务 / 兜底', repo: 'unsloth/Qwen3.5-2B-GGUF', url: 'https://hf-mirror.com/unsloth/Qwen3.5-2B-GGUF/resolve/main/Qwen3.5-2B-Q4_K_M.gguf', sha256: 'aaf42c8b7c3cab2b', bytes: 1280835840 }
      },
      caps: {
        console: '只读问答 / 简单意图路由 / 兜底；不执行重写操作（写操作一律由宿主白名单 + confirm 硬闸门拦截）。0.8B 控制台 68.8 C（违规 4）仅只读可用；2B 控制台 82.8 B（工具 80.9 / 多轮 100 / 简洁 100）。',
        lyric: '0.8B：不用于找词（29-case 17 正确 / 8 错版，F1 0.6804）→ 只做只读解释/轻量校验；2B：找词可用（29-case 21 正确 / 4 错版 / 4 弃答，F1 0.8138，0.32s/首）。',
        workflow: '字幕/歌词默认走程序化：B 站现成字幕 + 多源 LRC + 缓存；轻量 AI 节点（2B）可做候选选源 / 读音猜词 / 分块打轴校验；0.8B 不跑 AI 歌词工作流。'
      },
      evidence: '0.8B：29-case 17/8/4（F1 0.6804，0.23s/首）· 控制台 68.8 C · 意图 10/20；2B：29-case 21/4/4/0（F1 0.8138，0.32s/首）· 控制台 82.8 B · 意图 12/20',
      upgrade_tip: '升级 t1 标准档（Qwen3.5-4B）：需可用内存 ≥6.2GB（推荐 16GB 机）或独显空闲显存 ≥3.6GB（独显 ≥4GB）',
      online_alt: '弱机/离线替代：本地 Spark-X2.6-1.7B（找词最强 1B，1.65GB，29-case 24/29）或 DeepSeek（更准，需付费 Key）'
    },
    t1: {
      no: 1, name: '标准', short: '标准', title: '标准档 · 控制台/歌词主力', defaultVariant: '4b',
      variants: {
        '4b': { model_id: 'local_qwen35_4b', name: 'Qwen3.5-4B', params: '4.4B', quant: 'Q4_K_M', file: 'Qwen3.5-4B-Q4_K_M.gguf', size_gb: 2.6, port: 18102, context: 16384, license: 'Apache-2.0', weights_gb: 2.6, kv_gb: 1.0, runtime_gb: 0.6, app_reserve_gb: 1.6, concurrency_gb: 0.4, disk_gb: 2.7, min_avail_ram_gb: 6.2, rec_ram_gb: 16, min_free_vram_gb: 3.6, min_threads: 4, min_total_ram_gb: 8, gpu_only: false, gateway: false, backend: ['cuda', 'vulkan', 'cpu'], speed: '≈0.68s/首（GPU 评测 0.68s）；纯 CPU 明显变慢', source_label: '本地 llama-server', role: '控制台、意图路由、歌词工作流主力（16GB 机推荐）', repo: 'unsloth/Qwen3.5-4B-GGUF', url: 'https://hf-mirror.com/unsloth/Qwen3.5-4B-GGUF/resolve/main/Qwen3.5-4B-Q4_K_M.gguf', sha256: '00fe7986ff5f6b46', bytes: 2740937888 }
      },
      caps: {
        console: '控制台 / MCP 主力：95.0 A+（工具 95.7 / 参数 96.8 / 简洁 98.1 / 违规 2）；意图阶梯 14/20；工具调用、多轮、意图路由主用，写操作仍由宿主白名单 + confirm 硬闸门。',
        lyric: '找词 29-case 19 正确 / 4 错版 / 6 弃答（65.5%，F1 0.7191，0.68s/首）；旧 6 锚点 4/6；难例弃答偏多。',
        workflow: '字幕/歌词 AI 工作流主力：选源 / 读音猜词 / 分块打轴校验（宿主逐块校验 + 低置信回退程序化/人工）；长混剪难例交给 t2/t3。'
      },
      evidence: '29-case 19/4/6/0（65.5%，F1 0.7191，0.68s/首）· 控制台 95.0 A+（违规 2）· 意图 14/20 · 旧 6 锚点 4/6',
      upgrade_tip: '升级 t2 高配档（Qwen3.5-9B）：需独显 ≥8GB（空闲显存 ≥6.5GB）+ 内存 ≥16GB；8GB 机不可达',
      online_alt: '在线替代：DeepSeek（控制台 97.7 A+）/ Ling-3.3-flash / 千问网页端（登录后免费）'
    },
    t2: {
      no: 2, name: '高配', short: '高配', title: '高配档 · 本地全能', defaultVariant: '9b',
      variants: {
        '9b': { model_id: 'local_qwen35_9b', name: 'Qwen3.5-9B', params: '9B', quant: 'Q4_K_M', file: 'Qwen3.5-9B-Q4_K_M.gguf', size_gb: 5.4, port: 18104, context: 16384, license: 'Apache-2.0', weights_gb: 5.3, kv_gb: 1.5, runtime_gb: 1.0, app_reserve_gb: 2.0, concurrency_gb: 0.5, disk_gb: 5.6, min_avail_ram_gb: 0, rec_ram_gb: 32, min_free_vram_gb: 6.5, min_threads: 1, min_total_ram_gb: 16, gpu_only: true, gateway: false, backend: ['cuda', 'vulkan'], speed: '≈1.31s/首（GPU 评测；首 token 较慢）', source_label: '本地 llama-server', role: '本地全能、长混剪 / 复杂仲裁；16GB 仅在独显 ≥8GB 或高配可用，8GB 机明确不可达', repo: 'unsloth/Qwen3.5-9B-GGUF', url: 'https://hf-mirror.com/unsloth/Qwen3.5-9B-GGUF/resolve/main/Qwen3.5-9B-Q4_K_M.gguf', sha256: '03b74727a860a563', bytes: 5680522464 }
      },
      caps: {
        console: '本地全能高配：控制台 95.7 A+（工具 95.2 / 安全 95.2 / 违规 1）；意图阶梯 17/20（主行为 8/10）；复杂仲裁 / 多步任务本地首选。',
        lyric: '本地最准：29-case 20 正确 / 3 错版 / 6 弃答（69.0%，F1 0.7716，1.31s/首）；旧 6 锚点 6/6；长混剪难例本地首选。',
        workflow: '全量 AI 歌词工作流（找词 / 选版 / 读音猜词 / 分块打轴 / 校验 / 解释）；长混剪复杂仲裁本地首选。'
      },
      evidence: '29-case 20/3/6/0（69.0%，F1 0.7716，1.31s/首）· 控制台 95.7 A+（违规 1）· 意图 17/20 · 旧 6 锚点 6/6 · 常驻显存 ≈6.0GB',
      upgrade_tip: '升级 t3 网关档（千问四 A35B）：启动 8091 外部网关（python D:\\AI\\ctl\\ai_ctl.py start），或高配机（64GB 内存 + ≥24GB 显存）',
      online_alt: '在线替代：DeepSeek deepseek-flash（6 难例 6/6、控制台 97.7 A+）/ 千问网页端（登录后免费）'
    },
    t3: {
      no: 3, name: '网关档', short: '千问四 A35B', title: '网关档 · 千问四 A35B（最高升级）', defaultVariant: 'gw',
      variants: {
        'gw': { model_id: 'local_qwen4_35b', name: 'Qwen4-35B-A3B（千问四 A35B）', params: '35B 总参 / ≈3B 激活（MoE）', quant: '外部网关托管', file: '', size_gb: 0, port: 8091, context: 32768, license: '见网关模型卡（Qwen 许可）', weights_gb: 0, kv_gb: 0, runtime_gb: 0, app_reserve_gb: 0, concurrency_gb: 0, disk_gb: 0, min_avail_ram_gb: 0, rec_ram_gb: 64, min_free_vram_gb: 24, min_threads: 1, min_total_ram_gb: 64, gpu_only: true, gateway: true, backend: ['cuda', 'gateway'], speed: '≈21s/首（重模型网关）', source_label: '8091 外部网关（D:\\AI\\ctl\\ai_ctl.py 管理，面板不启停）', role: 'MCP 多步任务 / 顶配仲裁 / 长上下文；本地不加载（网关托管，≈20GB 在网关机/SSD）', role_long: '真实预算：本机不加载权重（0GB 本地内存/显存/磁盘）；网关机 ≈20GB 权重 + 长上下文 KV；本机仅需浏览器/应用预留 → 需 8091 网关在线或高配机（64GB 内存 + ≥24GB 显存）' }
      },
      caps: {
        console: '顶配全功能（千问四 A35B）：MCP 多步任务 / 顶配仲裁 / 长上下文最稳（旧 6 锚点 6/6、≈21s/首 重模型；写操作仍走宿主白名单 + confirm）。',
        lyric: '顶配兜底：长混剪难例 / 低置信仲裁（旧口径 6/6）；延迟高 → 只在难例 / 低置信时调用。',
        workflow: '网关 / 在线全量工作流：找词 / 读音猜词 / 分块打轴 / 校验 / 解释；由 8091 网关托管，面板不启停该进程。'
      },
      evidence: '旧 6 锚点 6/6（21.11s/首，重资源外部网关）；本波次未重测 29-case / 控制台；作为最高升级 / 网关顶配位',
      upgrade_tip: '启动 8091 外部网关：python D:\\AI\\ctl\\ai_ctl.py start；或在线替代：DeepSeek / Ling / 千问网页端',
      online_alt: '在线高配替代：DeepSeek deepseek-flash / Ling-3.3-flash / 千问网页端（登录后免费）'
    }
  };
  var PLUGINS = [
    { id: 'lyric_rerank', label: 'Spark-X2.6-1.7B', model_id: 'local_spark_1_7b', params: '1.71B dense', quant: 'Q4_K_M', size_gb: 1.65, disk_gb: 1.7, port: 18205, license: 'Apache-2.0', weights_gb: 1.7, kv_gb: 0.4, runtime_gb: 0.4, app_reserve_gb: 1.5, concurrency_gb: 0.3, speed: '≈0.33s/首', role: '找词 / 候选重排特化', tag: '实验 / 可选', file: 'Spark-X2.6-1.7B-Q4_K_M.gguf', repo: 'XHToken/Spark-X2.6-1.7B-GGUF', url: 'https://modelscope.cn/models/XHToken/Spark-X2.6-1.7B-GGUF/resolve/master/Spark-X2.6-1.7B-Q4_K_M.gguf', sha256: '7abd9859c10924be', note: '实验/可选：找词特化最强（29-case 24 正确 / 1 错版，82.8%，0.33s/首；控制台 69.6 C 弱）；不进默认路由', caps: { console: '控制台 69.6 C（违规 8）→ 不主持控制台', lyric: '找词/候选重排特化：29-case 24 正确 / 1 错版（82.8%，F1 0.8671）', workflow: '找词选源 / 候选重排（高置信）；控制台与写操作交给主档' } },
    { id: 'json_fallback', label: 'Qwen3-4B-Instruct-2507', model_id: 'local_qwen3_4b', params: '4B', quant: 'Q4_K_M', size_gb: 2.3, disk_gb: 2.4, port: 18101, license: 'Apache-2.0', weights_gb: 2.4, kv_gb: 0.8, runtime_gb: 0.6, app_reserve_gb: 1.5, concurrency_gb: 0.3, speed: '≈0.81s/首', role: '旧硬件 / JSON 安全回退', tag: '实验 / 可选', file: 'Qwen3-4B-Instruct-2507-Q4_K_M.gguf', repo: 'unsloth/Qwen3-4B-Instruct-2507-GGUF', url: 'https://hf-mirror.com/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen3-4B-Instruct-2507-Q4_K_M.gguf', sha256: '3605803b982cb64a', note: '实验/可选：旧硬件 / JSON 安全回退（控制台 90.7 A、安全 100、意图 16/20）；不进默认路由', caps: { console: '控制台 90.7 A（安全 100、多轮 100、违规 1）', lyric: '找词 29-case 19/4/4 + 2 格式失败（65.5%，F1 0.7494）', workflow: '旧硬件 / JSON 严格回退（意图 16/20，0 个 0 分项）' } },
    { id: 'multimodal', label: 'Gemma-4-E2B', model_id: 'ext_gemma4_e2b', params: '5.1B 总 / 2.3B 有效', quant: 'Q4_K_M', size_gb: 2.9, disk_gb: 2.9, port: 18204, license: 'Apache-2.0', weights_gb: 2.9, kv_gb: 0.6, runtime_gb: 0.6, app_reserve_gb: 1.5, concurrency_gb: 0.3, speed: '≈0.72s/首', role: '多模态可选', tag: '实验 / 可选', file: 'gemma-4-E2B-it-Q4_K_M.gguf', repo: 'unsloth/gemma-4-E2B-it-GGUF', url: 'https://hf-mirror.com/unsloth/gemma-4-E2B-it-GGUF/resolve/main/gemma-4-E2B-it-Q4_K_M.gguf', sha256: '740185b21d22ceb8', note: '实验/可选：多模态可选；不进默认路由（歌词 3 次格式失败 + 控制台 68.6 C 调禁用写工具）', caps: { console: '控制台 68.6 C（调禁用写工具 → 不主持控制台）', lyric: '找词 29-case 21 正确但 3 次格式失败（F1 0.7726）', workflow: '多模态可选（意图 16/20 最高）；默认不进路由' } },
    { id: 'tiny_readonly', label: 'Qwen3.5-0.8B', model_id: 'local_qwen35_0_8b', params: '0.8B', quant: 'Q4_K_M', size_gb: 0.5, disk_gb: 0.55, port: 18201, license: 'Apache-2.0', weights_gb: 0.5, kv_gb: 0.3, runtime_gb: 0.3, app_reserve_gb: 1.2, concurrency_gb: 0.3, speed: '≈0.23s/首', role: '只读兜底（插件版）', tag: '实验 / 可选', file: 'Qwen3.5-0.8B-Q4_K_M.gguf', repo: 'unsloth/Qwen3.5-0.8B-GGUF', url: 'https://hf-mirror.com/unsloth/Qwen3.5-0.8B-GGUF/resolve/main/Qwen3.5-0.8B-Q4_K_M.gguf', sha256: 'bd258782e35f7f45', note: '实验/可选：只读兜底插件版（与 t0 共用权重）；不进默认路由', caps: { console: '只读问答 / 简单路由（68.8 C，仅只读）', lyric: '不用于找词（17 正确 / 8 错版）', workflow: '只读兜底（与 t0 共用权重）；不跑 AI 歌词工作流' } }
  ];
  var LEGACY8 = [
    { no: 1, id: 't1_0_8b', label: '0.8B 只读兜底', maps_to: 't0', maps_label: 't0 极低配（0.8B 变体）' },
    { no: 2, id: 't2_2b', label: 'Qwen3.5-2B 标准全能', maps_to: 't0', maps_label: 't0 极低配（16GB 默认 2B 变体）' },
    { no: 3, id: 't3_spark_1_7b', label: 'Spark-X2.6-1.7B 找词特化', maps_to: 'plugin:lyric_rerank', maps_label: '高级插件 lyric_rerank' },
    { no: 4, id: 't4_qwen3_1_7b', label: 'Qwen3-1.7B 轻量实验', maps_to: 't1', maps_label: 't1 标准档（实验备选，未进主档）' },
    { no: 5, id: 't5_qwen3_4b_2507', label: 'Qwen3-4B-2507 安全均衡', maps_to: 'plugin:json_fallback', maps_label: '高级插件 json_fallback' },
    { no: 6, id: 't6_qwen35_4b', label: 'Qwen3.5-4B 控制台最强', maps_to: 't1', maps_label: 't1 标准档' },
    { no: 7, id: 't7_qwen35_9b', label: 'Qwen3.5-9B 本地高配', maps_to: 't2', maps_label: 't2 高配档' },
    { no: 8, id: 't8_qwen4_35b', label: '千问四 A35B 顶配全功能', maps_to: 't3', maps_label: 't3 网关档' }
  ];
  var ST_CLS = { running: 'ok', downloaded: 'warn', not_downloaded: 'warn', missing: 'bad', need_gateway: 'warn', locked: 'mute' };
  var ST_IC = { running: '▶', downloaded: '◐', not_downloaded: '○', missing: '○', need_gateway: '⇄', locked: '🔒' };
  var ST_LABEL = {
    running: '已部署 · 运行中', downloaded: '已部署 · 未启动（可一键启动）', not_downloaded: '未部署（可一键后台下载并部署）',
    missing: '未部署（无已验证下载源，需手动放置）', need_gateway: '需启动 8091 网关', locked: '不可达（已锁定）'
  };
  var BN_LABEL = { ram: '缺内存', vram: '缺显存', disk: '缺磁盘', gateway: '网关离线', license: '许可证未接受' };

  var TIER_ITEM = {
    u: ITEM_U, t: 'AI 档位 / 预算（自动推荐 + 4 主档：极低配 → 标准 → 高配 → 千问四 A35B 网关）',
    h: '主视图只展示 4 个主档：整条滑条 4 档始终完整可见，自动推荐当前实际档；每档写明模型/大小/量化/来源、能做什么（对话/MCP + 字幕/歌词工作流）与真实运行预算（权重+KV+运行时+应用预留+并发余量）；不可达档灰色锁定并写明瓶颈（缺内存/缺显存/缺磁盘/网关离线），滑条拖不过本机上限。高级模式里才展开插件（实验/可选，不进默认路由）与旧 8 刻度折叠映射。',
    kw: 'AI 档位 预算 滑块 slider 4档 极低配 标准 高配 网关 千问四 A35B 0.8B 2B 4B 9B 35B 显存 内存 锁定 瓶颈 自动推荐 一键部署 插件 lyric_rerank json_fallback multimodal tiny_readonly ai_tier',
    st: 'live'
  };
  var TIER_SEC = { id: SEC_ID, t: 'AI 档位 / 预算（自动推荐 + 4 主档可拉 Bar · 锁档瓶颈 / 高级插件层）', items: [TIER_ITEM], __w56t: 1 };

  var Q = { plan: null, raw: null, src: '', at: 0, busy: false, busyFetch: false, preview: 0, previewLocked: 0, msg: '', msgCls: '',
            dragging: false, advanced: false, act: {}, ensured: {}, err: '', dlTimer: null, lastLs: '', route: null };
  var errs = [];

  function $(s, r){ try{ return (r || document).querySelector(s); }catch(e){ return null; } }
  function byId(i){ try{ return document.getElementById(i); }catch(e){ return null; } }
  function err(m){ try{ errs.push(String(m)); if (errs.length > 30) errs.shift(); }catch(e){} }
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]; }); }
  function num(v, d){ var n = parseFloat(v); return isFinite(n) ? n : (d == null ? 0 : d); }
  function round1(v){ return Math.round(num(v) * 10) / 10; }
  function fmtG(v){ var s = num(v).toFixed(1); return s.slice(-2) === '.0' ? s.slice(0, -2) : s; }
  function fmtMB(gb){ return fmtG(gb) + ' GB'; }
  function fmtSz(v){ var s = num(v).toFixed(2); s = s.replace(/0+$/, '').replace(/\.$/, ''); return s; }
  function fmtMB2(gb){ return fmtSz(gb) + ' GB'; }
  var MODELS_DIR_HINT = 'D:\\AI\\models_small';
  function dlHint(v){
    if (!v || v.gateway || !v.file || !v.url) return '';
    return 'curl.exe -L --retry 3 -C - -o "' + MODELS_DIR_HINT + '\\' + v.file + '" "' + v.url + '"';
  }
  function fmtTime(ts){ try{ if (!ts) return '—'; var d = new Date(ts * 1000); function p(n){ return n < 10 ? ('0' + n) : ('' + n); } return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds()); }catch(e){ return '—'; } }
  function toast(m){ try{ if (typeof toastSafe === 'function'){ toastSafe(String(m), 1900); return; } }catch(e){} try{ console.log('[AI档位] ' + m); }catch(e2){} }

  /* =====================================================================
   * 纯函数：契约（/api/hardware + /api/models/catalog + /api/models/status）→ 4 主档 plan
   * （与后端 ai_ability_api.w56_plan 同口径；status.tiers.t* 的 reachable/bottleneck 优先覆盖）
   * ===================================================================== */
  function normHw(hw){
    hw = hw || {};
    var ram = hw.ram || {}, vram = hw.vram || {}, gpu = hw.gpu || {}, cpu = hw.cpu || {}, disk = hw.disk || {};
    var ramTotal = num(ram.total_gb) || round1(num(hw.ram_total_mb) / 1024);
    var ramAvail = num(ram.avail_gb) || round1(num(hw.ram_avail_mb) / 1024) || ramTotal;
    var cores = parseInt(cpu.cores || 0, 10) || parseInt(hw.cpu_logical || 0, 10) || 0;
    var ramUnknown = !(ramTotal > 0);
    if (ramUnknown){ ramTotal = 8; ramAvail = 4.8; cores = cores || 4; }
    if (!(cores > 0)) cores = 1;
    if (ramTotal > 0 && ramAvail > ramTotal) ramAvail = ramTotal;
    var vramTotal = Math.max(0, num(vram.total_gb) || round1(num(hw.vram_total_mb) / 1024));
    var vramFree = num(vram.free_gb) || round1(num(hw.vram_free_mb) / 1024);
    if (vramTotal > 0){ vramFree = Math.max(0, Math.min(vramFree, vramTotal)); } else { vramTotal = 0; vramFree = 0; }
    var gpuName = String(gpu.name || hw.gpu_name || '');
    var hasGpu = !!gpuName || vramTotal > 0 || !!hw.has_nvidia;
    var backend = String(gpu.backend || (hasGpu ? (/nvidia/i.test(gpuName) ? 'cuda' : 'vulkan') : 'cpu'));
    var df = disk.models_free_gb;
    var diskFree = (df === undefined || df === null) ? -1 : num(df, -1);
    var gwRaw = hw.gateway_8091_up;
    if (gwRaw === undefined) gwRaw = hw.gateway_up;
    var gwKnown = (gwRaw !== undefined && gwRaw !== null);
    var gw = (gwRaw === true || gwRaw === 1 || gwRaw === '1' || gwRaw === 'true');
    return { ram_total_gb: round1(ramTotal), ram_avail_gb: round1(ramAvail), ram_unknown: ramUnknown,
             vram_total_gb: round1(vramTotal), vram_free_gb: round1(vramFree), has_gpu: hasGpu, gpu_name: gpuName, backend: backend,
             cores: cores, cpu_name: String(cpu.name || hw.cpu_name || ''), disk_free_gb: round1(diskFree),
             gateway_up: gw, gateway_known: gwKnown, os: String(hw.os || '') };
  }
  function bnLabel(bn){ return BN_LABEL[String(bn || '')] || (bn ? String(bn) : ''); }
  function statusCls(st){ return ST_CLS[st] || 'mute'; }

  function needOf(v, highspec){
    return { ram_gb: num(v.min_avail_ram_gb) || num(v.min_total_ram_gb), ram_total_gb: num(v.min_total_ram_gb), vram_gb: num(v.min_free_vram_gb),
             disk_gb: num(v.disk_gb), threads: parseInt(v.min_threads || 1, 10) || 1, gpu_only: !!v.gpu_only, highspec: !!highspec };
  }
  function reachOf(v, h, installed){
    if (v.gateway){
      if (h.gateway_up) return { reachable: true, bottleneck: '', blocked_by: [], via: 'gateway', need: {}, lock_reason: '' };
      var high = h.ram_total_gb >= 64 && h.vram_total_gb >= 24;
      var cur = h.vram_total_gb <= 0 ? ('内存 ' + fmtG(h.ram_total_gb) + 'GB / 无独显') : ('内存 ' + fmtG(h.ram_total_gb) + 'GB / 显存 ' + fmtG(h.vram_total_gb) + 'GB');
      return { reachable: false, bottleneck: 'gateway', blocked_by: ['gateway'], via: '', need: needOf(v, high),
               lock_reason: '网关离线：需 8091 网关在线（' + GATEWAY_CMD + '），或高配机（内存 ≥64GB + 显存 ≥24GB）' + (high ? '（当前硬件已达高配门槛，启动网关即可启用）' : ('；当前 ' + cur + '，硬件也未达高配门槛')) };
    }
    var minTotal = num(v.min_total_ram_gb), minAvail = num(v.min_avail_ram_gb), minVram = num(v.min_free_vram_gb), minThr = parseInt(v.min_threads || 1, 10) || 1;
    var gpuOnly = !!v.gpu_only;
    var gpuOk = h.vram_total_gb > 0 && h.vram_free_gb >= minVram && h.ram_avail_gb >= 2.0;
    var cpuOk = (!gpuOnly) && h.ram_avail_gb >= minAvail && h.ram_total_gb >= minTotal && h.cores >= minThr;
    if (gpuOk) return { reachable: true, bottleneck: '', blocked_by: [], via: 'gpu', need: {}, lock_reason: '' };
    if (cpuOk) return { reachable: true, bottleneck: '', blocked_by: [], via: 'cpu', need: {}, lock_reason: '' };
    var blocked = [];
    if (minVram > 0 && h.vram_free_gb < minVram) blocked.push('vram');
    if ((!gpuOnly) && (h.ram_avail_gb < minAvail || h.ram_total_gb < minTotal || h.cores < minThr)) blocked.push('ram');
    if (gpuOnly && (h.ram_total_gb < minTotal || h.ram_avail_gb < 2.0) && blocked.indexOf('ram') < 0) blocked.push('ram');
    var bn = gpuOnly ? (blocked.indexOf('ram') >= 0 ? 'ram' : 'vram') : (blocked.indexOf('ram') >= 0 ? 'ram' : (blocked.indexOf('vram') >= 0 ? 'vram' : 'ram'));
    return { reachable: false, bottleneck: bn, blocked_by: blocked, via: '', need: needOf(v), lock_reason: '' };
  }
  function lockReasonOf(tier, v, h, rc){
    if (rc && rc.lock_reason) return rc.lock_reason;
    var ramT = fmtG(h.ram_total_gb), ramA = fmtG(h.ram_avail_gb);
    var hasGpu = h.vram_total_gb > 0;
    var vramT = fmtG(h.vram_total_gb), vramF = fmtG(h.vram_free_gb);
    var curGpu = hasGpu ? ('显存 ' + vramT + 'GB（空闲 ' + vramF + 'GB）') : '无独显';
    if (tier === 't2'){
      if (h.ram_total_gb < 16) return '缺内存：Qwen3.5-9B 需 ≥16GB 内存 + 独显 ≥8GB（空闲显存 ≥6.5GB）；当前内存 ' + ramT + 'GB / ' + curGpu + ' → 8GB 机明确不可达，不推荐';
      return '缺显存：Qwen3.5-9B 需独显 ≥8GB（空闲显存 ≥6.5GB）+ ≥16GB 内存；当前 ' + curGpu + ' / 内存 ' + ramT + 'GB → 8GB 机明确不可达，不推荐';
    }
    if (tier === 't1') return '缺内存：Qwen3.5-4B 需可用内存 ≥6.2GB（推荐 16GB 机）或独显空闲显存 ≥3.6GB；当前可用内存 ' + ramA + 'GB（总 ' + ramT + 'GB）/ ' + curGpu + ' → 8GB 机仅短上下文临时运行，不推荐常驻';
    if (tier === 't0') return '缺内存：需可用内存 ≥' + fmtG(v.min_avail_ram_gb) + 'GB 或显存 ≥' + fmtG(v.min_free_vram_gb) + 'GB；当前可用内存 ' + ramA + 'GB（总 ' + ramT + 'GB）/ ' + curGpu;
    return '当前硬件不满足该档预算：内存 ' + ramT + 'GB（可用 ' + ramA + 'GB）/ ' + curGpu;
  }
  function resolveVariant(tier, v, h, installed){
    var rc = reachOf(v, h, installed);
    var dgb = num(v.disk_gb);
    if (rc.reachable && !installed && h.disk_free_gb >= 0 && dgb > 0 && h.disk_free_gb < dgb + 0.5){
      var nd = needOf(v); nd.disk_gb = dgb;
      return { reachable: false, bottleneck: 'disk', blocked_by: ['disk'], via: '', need: nd,
               lock_reason: '缺磁盘：需 ≥' + fmtG(dgb + 0.5) + ' GB 可用（权重 ' + fmtG(dgb) + ' GB + 余量 0.5GB），当前模型目录可用 ' + fmtG(h.disk_free_gb) + ' GB' };
    }
    if (!rc.reachable && !rc.lock_reason) rc.lock_reason = lockReasonOf(tier, v, h, rc);
    return rc;
  }
  function budgetOf(v){
    var w = num(v.weights_gb), kv = num(v.kv_gb), rt = num(v.runtime_gb), ar = num(v.app_reserve_gb), cq = num(v.concurrency_gb), asr = num(v.asr_reserve_gb);
    var total = Math.round((w + kv + rt + ar + cq + asr) * 100) / 100;
    return { weights_gb: w, kv_gb: kv, runtime_gb: rt, app_reserve_gb: ar, concurrency_gb: cq, asr_reserve_gb: asr, total_gb: total,
             formula: '权重' + fmtG(w) + '+KV' + fmtG(kv) + '+运行时' + fmtG(rt) + '+应用预留' + fmtG(ar) + '+并发余量' + fmtG(cq) + (asr > 0 ? ('+ASR预留' + fmtG(asr)) : '') + '=' + fmtG(total) + 'GB',
             min_ram_gb: num(v.min_avail_ram_gb), rec_ram_gb: num(v.rec_ram_gb), min_vram_gb: num(v.min_free_vram_gb), disk_gb: num(v.disk_gb),
             min_total_ram_gb: num(v.min_total_ram_gb), min_threads: parseInt(v.min_threads || 1, 10) || 1, context: parseInt(v.context || 0, 10) || 0,
             backend: (v.backend || []).slice ? (v.backend || []).slice() : [], speed: String(v.speed || ''), size_gb: num(v.size_gb) };
  }
  function overlayVariant(base, ent){
    if (!ent) return base;
    var v = {}; for (var k in base){ if (Object.prototype.hasOwnProperty.call(base, k)) v[k] = base[k]; }
    var map = { weights_gb: 'weights_gb', kv_gb: 'kv_gb', runtime_gb: 'runtime_gb', app_reserve_gb: 'app_reserve_gb', concurrency_gb: 'concurrency_gb',
                asr_reserve_gb: 'asr_reserve_gb', disk_gb: 'disk_gb', min_ram_gb: 'min_avail_ram_gb', rec_ram_gb: 'rec_ram_gb', min_vram_gb: 'min_free_vram_gb',
                min_total_ram_gb: 'min_total_ram_gb', min_threads: 'min_threads', context: 'context', quant: 'quant', license: 'license', file: 'file',
                port: 'port', size_gb: 'size_gb', speed: 'speed', name: 'name', params: 'params', model_id: 'model_id', role: 'role', source: 'source_label',
                url: 'url', repo: 'repo', sha256: 'sha256', bytes: 'bytes' };
    for (var ck in map){ if (ent[ck] !== undefined && ent[ck] !== null && ent[ck] !== '') v[map[ck]] = ent[ck]; }
    if (ent.backend && ent.backend.length) v.backend = ent.backend.slice();
    if (ent.gateway !== undefined) v.gateway = !!ent.gateway;
    if (ent.gpu_only !== undefined) v.gpu_only = !!ent.gpu_only;
    if (ent.download && typeof ent.download === 'object'){
      v.sha256 = String(ent.download.sha256 || v.sha256 || '');
      v.bytes = num(ent.download.bytes, num(v.bytes));
      v.repo = String(ent.download.repo || v.repo || '');
      v.url = String(ent.download.url || '');
    }
    return v;
  }
  function pickVariant(tier, variants, prefModel, ramTotal){
    if (tier !== 't0'){ return META[tier].defaultVariant; }
    var auto = ramTotal >= 16 ? '2b' : '0.8b';
    var order = [];
    if (variants[prefModel]) order.push(prefModel);
    if (variants[auto] && order.indexOf(auto) < 0) order.push(auto);
    var keys = ['0.8b', '2b'];
    for (var j = 0; j < keys.length; j++){ if (variants[keys[j]] && order.indexOf(keys[j]) < 0) order.push(keys[j]); }
    for (var m = 0; m < order.length; m++){ if (variants[order[m]] && variants[order[m]].reachable) return order[m]; }
    return order[0] || '0.8b';
  }
  function mapModelState(ms, stt, downloadable){
    var s = (ms && ms.state) || (stt && stt.state) || '';
    s = String(s || '').toLowerCase();
    if (s === 'running' || s === 'ready') return 'running';
    if (s === 'downloaded' || s === 'installed' || s === 'deployed' || s === 'stopped' || s === 'idle') return (ms && ms.running) ? 'running' : 'downloaded';
    if (s === 'not_downloaded' || s === 'missing' || s === 'not_installed' || s === 'absent') return downloadable ? 'not_downloaded' : 'missing';
    if (ms && ms.running) return 'running';
    if (ms && ms.installed) return 'downloaded';
    if (ms && ms.deployed) return 'downloaded';
    return downloadable ? 'not_downloaded' : 'missing';
  }
  function buildPlanFromContract(hw, cat, st, ab){
    var h = normHw(hw);
    st = st || {}; cat = cat || {}; ab = ab || {};
    var stTiers = st.tiers || {}, stModels = st.models || {};
    if (!h.gateway_known){
      var t3s = stTiers.t3 || {};
      if (t3s.state === 'running' || (t3s.reachable === true && !t3s.bottleneck)) h.gateway_known = true, h.gateway_up = true;
      else if (st.gateway_8091_up === true) h.gateway_known = true, h.gateway_up = true;
      else if (t3s.bottleneck === 'gateway' || t3s.reachable === false) h.gateway_up = false;
    }
    var catTiers = {}, catPlugins = {};
    (cat.tiers || []).forEach(function(e){ if (!e) return; var tid = String(e.tier || e.id || ''); if (META[tid]) catTiers[tid] = e; });
    (cat.plugins || []).forEach(function(e){ if (e && e.id) catPlugins[String(e.id)] = e; });
    var prefs = (ab && ab.prefs) || st.prefs || {};
    var prefModel = String(prefs.ai_tier_model || st.selected_model || 'auto').toLowerCase();
    if (['0.8b', '2b'].indexOf(prefModel) < 0) prefModel = 'auto';
    var enabledPlugins = (prefs.ai_plugins && prefs.ai_plugins.slice) ? prefs.ai_plugins.slice() : ((st.selected_plugins && st.selected_plugins.slice) ? st.selected_plugins.slice() : []);
    var rows = [];
    TIER_IDS.forEach(function(tid){
      var meta = META[tid];
      var ce = catTiers[tid] || null;
      var vs = {};
      for (var vk in meta.variants){
        if (!Object.prototype.hasOwnProperty.call(meta.variants, vk)) continue;
        var vent = ce ? ((ce.variants && ce.variants[vk]) || (vk === meta.defaultVariant ? ce : null)) : null;
        var v = overlayVariant(meta.variants[vk], vent);
        var mid = String(v.model_id);
        var ms = stModels[mid] || null;
        var installed = ms ? (ms.installed === true || ms.running === true || ms.deployed === true || ms.state === 'downloaded' || ms.state === 'running') : false;
        var downloadable = ms && ms.downloadable !== undefined ? !!ms.downloadable : !!(v.sha256 && v.bytes);
        var rc = resolveVariant(tid, v, h, installed);
        var stt = stTiers[tid] || null;
        if (stt && typeof stt.reachable === 'boolean'){
          if (stt.reachable === false){
            rc.reachable = false;
            if (stt.bottleneck || (stt.blocked_by && stt.blocked_by.length)){ rc.bottleneck = stt.bottleneck || stt.blocked_by[0]; rc.blocked_by = (stt.blocked_by && stt.blocked_by.slice) ? stt.blocked_by.slice() : [rc.bottleneck]; }
            if (rc.bottleneck === 'disk'){ rc.disk_locked = true; }
            rc.lock_reason = stt.lock_reason || stt.reason || rc.lock_reason || lockReasonOf(tid, v, h, rc);
            if (!rc.lock_reason) rc.lock_reason = lockReasonOf(tid, v, h, rc);
            rc.need = rc.need || {};
            if (stt.need_ram_gb != null) rc.need.ram_gb = num(stt.need_ram_gb);
            if (stt.need_vram_gb != null) rc.need.vram_gb = num(stt.need_vram_gb);
            if (stt.need_disk_gb != null) rc.need.disk_gb = num(stt.need_disk_gb);
            rc.need.ram_gb = num(rc.need.ram_gb, num(v.min_avail_ram_gb) || num(v.min_total_ram_gb));
            rc.need.vram_gb = num(rc.need.vram_gb, num(v.min_free_vram_gb));
            rc.need.disk_gb = num(rc.need.disk_gb, num(v.disk_gb));
          } else if (tid !== 't0'){
            rc.reachable = true; rc.bottleneck = ''; rc.blocked_by = []; rc.lock_reason = ''; rc.via = stt.via || rc.via || '';
            if (!rc.via) rc.via = h.gateway_up && tid === 't3' ? 'gateway' : (h.vram_total_gb > 0 ? 'gpu' : 'cpu');
          }
        }
        var state;
        if (!rc.reachable) state = 'locked';
        else if (v.gateway) state = h.gateway_up ? 'running' : (stt && stt.state) || 'need_gateway';
        else state = mapModelState(ms, stt, downloadable);
        if (state === 'running' && stt && stt.state === 'downloaded') state = 'downloaded';
        if (v.gateway && !h.gateway_up) state = 'need_gateway';
        if (state === 'need_gateway' && !v.gateway) state = 'downloaded';
        vs[vk] = { tier: tid, variant: vk, model_id: mid, v: v, model: {
                    id: mid, model_id: mid, name: v.name, params: v.params, quant: v.quant, file: v.file, size_gb: num(v.size_gb), size_mb: Math.round(num(v.size_gb) * 1024),
                    port: parseInt(v.port || 0, 10), context: parseInt(v.context || 0, 10), license: v.license || '', source: v.gateway ? 'external_gateway' : 'local',
                    source_label: v.source_label || (v.gateway ? '外部网关' : '本地 llama-server'), backend: (v.backend || []).slice ? v.backend.slice() : [],
                    speed: v.speed || '', role: v.role || '', role_long: v.role_long || '', exists: installed, downloadable: downloadable, installed: installed, port_up: state === 'running' },
                  reachable: !!rc.reachable, locked: !rc.reachable, bottleneck: rc.bottleneck || '', blocked_by: rc.blocked_by || [], via: rc.via || '',
                  lock_reason: rc.lock_reason || '', need: rc.need || {}, need_ram_gb: num((rc.need || {}).ram_gb), need_vram_gb: num((rc.need || {}).vram_gb), need_disk_gb: num((rc.need || {}).disk_gb),
                  state: state, state_label: ST_LABEL[state] || state, installed: installed, deployed: (state === 'running' || state === 'downloaded' || state === 'need_gateway'), running: state === 'running',
                  budget: budgetOf(v),
                  download: { downloadable: downloadable, whitelisted: !!(v.sha256 || v.url), url: v.url || '', repo: v.repo || '', bytes: num(v.bytes), sha256: v.sha256 || '',
                              host: String(v.url || '').match(/^https?:\/\/([^\/]+)/) ? String(v.url || '').match(/^https?:\/\/([^\/]+)/)[1] : (v.sha256 ? (/modelscope/.test(String(v.repo || '')) ? 'modelscope.cn' : 'hf-mirror.com') : ''),
                              license: v.license || '', hint: downloadable ? dlHint(v) : '' } };
      }
      var activeVk = pickVariant(tid, vs, prefModel, h.ram_total_gb);
      var av = vs[activeVk] || vs[meta.defaultVariant];
      var anyReach = false; for (var k2 in vs){ if (vs[k2].reachable) anyReach = true; }
      var base = vs[meta.defaultVariant] || av;
      var rowLocked = !anyReach;
      var lockedBase = (av.locked ? av : base);
      rows.push({
        tier: tid, id: tid, no: meta.no, name: meta.name, short: meta.short, title: meta.title, label: meta.title,
        pid: av.model_id, model_id: av.model_id, active_variant: activeVk, model: av.model, variants: vs,
        caps: meta.caps, budget: av.budget, reachable: anyReach, locked: rowLocked,
        bottleneck: rowLocked ? lockedBase.bottleneck : '', blocked_by: rowLocked ? lockedBase.blocked_by : [], lock_reason: rowLocked ? lockedBase.lock_reason : '',
        need: rowLocked ? lockedBase.need : {}, need_ram_gb: rowLocked ? lockedBase.need_ram_gb : 0, need_vram_gb: rowLocked ? lockedBase.need_vram_gb : 0, need_disk_gb: rowLocked ? lockedBase.need_disk_gb : 0,
        via: av.via, state: rowLocked ? 'locked' : av.state, state_label: rowLocked ? ST_LABEL.locked : (ST_LABEL[av.state] || av.state),
        installed: av.installed, deployed: av.deployed, running: av.running, port_up: av.model.port_up, download: av.download,
        evidence: meta.evidence, upgrade_tip: meta.upgrade_tip, online_alt: meta.online_alt, role: av.model.role,
        legacy_budget: tid === 't0' ? 'eco' : (tid === 't1' ? 'balanced' : 'quality'),
        selected: false, current: false, recommended: false, is_max: false,
        gateway_up: h.gateway_up, highspec: (h.ram_total_gb >= 64 && h.vram_total_gb >= 24)
      });
    });
    var by = {}; rows.forEach(function(r){ by[r.tier] = r; });
    function recOf(){ return by.t3.reachable ? 't3' : (by.t2.reachable ? 't2' : (by.t1.reachable ? 't1' : 't0')); }
    var rec = recOf();
    var reachRows = rows.filter(function(r){ return r.reachable; });
    var maxRow = reachRows.length ? reachRows[reachRows.length - 1] : null;
    if (maxRow) maxRow.is_max = true;
    var sel = String(prefs.ai_tier || st.selected || 'auto').toLowerCase();
    if (TIER_IDS.indexOf(sel) < 0) sel = 'auto';
    var userLocked = false;
    var curRow = by[rec].reachable ? by[rec] : (maxRow || by.t0);
    if (sel !== 'auto'){ if (by[sel] && by[sel].reachable) curRow = by[sel]; else userLocked = true; }
    rows.forEach(function(r){ r.selected = (sel !== 'auto' && r.tier === sel); r.current = (r.tier === curRow.tier); r.recommended = (r.tier === rec); });
    var recReason;
    if (rec === 't3') recReason = '8091 网关在线 → 自动推荐 t3 千问四 A35B（网关/在线顶配）';
    else if (rec === 't2') recReason = '独显 ' + (h.gpu_name || 'GPU') + '（空闲显存 ' + fmtG(h.vram_free_gb) + 'GB）/ 内存 ' + fmtG(h.ram_total_gb) + 'GB → 自动推荐 t2 高配 Qwen3.5-9B（本地全能 / 长混剪复杂仲裁）';
    else if (rec === 't1') recReason = '可用内存 ' + fmtG(h.ram_avail_gb) + 'GB（总 ' + fmtG(h.ram_total_gb) + 'GB）/ ' + h.cores + ' 线程 → 自动推荐 t1 标准 Qwen3.5-4B（控制台 / 意图 / 歌词主力）；t2 需独显 ≥8GB，t3 需 8091 网关';
    else recReason = '可用内存 ' + fmtG(h.ram_avail_gb) + 'GB / ' + h.cores + ' 线程 → 自动推荐 t0 极低配 ' + curRow.model.name + '（只读兜底）；t1 需可用内存 ≥6.2GB 或独显空闲显存 ≥3.6GB，当前不可达';
    var ulNote = '';
    if (userLocked) ulNote = '已选 ' + sel + ' ' + (by[sel] ? by[sel].name : '') + ' 超出当前硬件可达范围（' + (by[sel] ? by[sel].lock_reason : '') + '）→ 实际按自动推荐 ' + rec + ' ' + by[rec].name + ' 运行';
    var t3 = by.t3;
    var topUpgrade = { tier: 't3', id: 't3', name: '千问四 A35B（Qwen4-35B-A3B）', pid: t3.model_id, reachable: t3.reachable, state: t3.state, state_label: t3.state_label,
                       gateway_up: h.gateway_up, highspec: t3.highspec, need: '需 8091 网关在线（' + GATEWAY_CMD + '），或高配机（64GB 内存 + ≥24GB 显存）',
                       line: '最高升级：千问四 A35B（Qwen4-35B-A3B）— 需 8091 网关在线，或高配机（64GB 内存 + ≥24GB 显存）', online_alt: t3.online_alt };
    // ---- 插件（高级模式）----
    var plugins = PLUGINS.map(function(p){
      var ce = catPlugins[p.id] || null;
      var ms = stModels[p.model_id] || null;
      var installed = ms ? (ms.installed === true || ms.running === true || ms.deployed === true || ms.state === 'downloaded' || ms.state === 'running') : false;
      var sizeGb = ce ? num(ce.size_gb, p.size_gb) : p.size_gb;
      var license = ce ? String(ce.license || p.license) : p.license;
      var downloadable = ms && ms.downloadable !== undefined ? !!ms.downloadable : !!(p.sha256 && num(p.bytes) > 0);
      var state = mapModelState(ms, null, downloadable);
      return { id: p.id, tier: 'plugin', plugin: true, label: p.label, name: p.label, model_id: p.model_id, params: p.params, quant: p.quant, size_gb: sizeGb, size_mb: Math.round(sizeGb * 1024),
               weights_gb: num((ce || {}).weights_gb, p.weights_gb), kv_gb: num((ce || {}).kv_gb, p.kv_gb), runtime_gb: num((ce || {}).runtime_gb, p.runtime_gb),
               app_reserve_gb: num((ce || {}).app_reserve_gb, p.app_reserve_gb), concurrency_gb: num((ce || {}).concurrency_gb, p.concurrency_gb), disk_gb: num((ce || {}).disk_gb, p.disk_gb),
               port: parseInt((ce || {}).port || p.port, 10), license: license, role: p.role, tag: p.tag, note: p.note, file: p.file, repo: p.repo, url: p.url, sha256: p.sha256,
               caps: p.caps, speed: p.speed, installed: installed, running: state === 'running', downloadable: downloadable, state: state, state_label: ST_LABEL[state] || state,
               enabled: enabledPlugins.indexOf(p.id) >= 0, default_route: false, budget: budgetOf(p) };
    });
    var diskFree = h.disk_free_gb;
    var hwSummary = { ram_total_gb: h.ram_total_gb, ram_avail_gb: h.ram_avail_gb, ram_unknown: h.ram_unknown, vram_total_gb: h.vram_total_gb, vram_free_gb: h.vram_free_gb,
                      gpu_name: h.gpu_name, backend: h.backend, has_gpu: h.has_gpu, cores: h.cores, cpu_name: h.cpu_name, disk_free_gb: diskFree,
                      gateway_up: h.gateway_up, gateway_port: 8091, os: h.os };
    var monitor = { provider: curRow.pid, model_id: curRow.model_id, tier: curRow.tier, label: curRow.model.name, port: curRow.model.port, port_up: curRow.port_up,
                    state: curRow.state, state_label: curRow.state_label, available: curRow.running, est_latency: curRow.budget.speed || '',
                    note: curRow.state === 'running' ? '当前档模型运行中（可用）' : (curRow.state === 'downloaded' ? '当前档模型已下载未启动（可一键启动；首次使用按需自动加载）' : (curRow.state === 'need_gateway' ? '需启动 8091 网关' : (curRow.state === 'locked' ? '当前档不可达（硬件锁定）' : '当前档模型未部署（可一键后台下载并部署）'))) };
    var maxLabel = maxRow ? maxRow.label : '';
    return {
      ok: true, version: 'w56-tier-1.0', source: 'frontend.buildPlanFromContract',
      hardware: hwSummary, tiers: rows, plugins: plugins, legacy8: LEGACY8.slice(),
      selected: sel, selected_model: prefModel, selected_plugins: enabledPlugins,
      current: curRow.tier, current_no: curRow.no, current_name: curRow.name,
      current_label: '自动推荐（当前实际档）：' + curRow.tier + ' · ' + curRow.name + '（' + curRow.model.name + '）',
      current_model_id: curRow.model_id, current_model_name: curRow.model.name,
      current_state: curRow.state, current_state_label: curRow.state_label,
      recommended: rec, recommended_no: by[rec].no, recommended_name: by[rec].name, recommended_model_id: by[rec].model_id,
      recommended_label: rec + ' · ' + by[rec].name + '（' + by[rec].model.name + '）', recommended_reason: recReason,
      max_reachable: maxRow ? maxRow.tier : '', max_no: maxRow ? maxRow.no : -1, max_name: maxRow ? maxRow.name : '', max_label: maxLabel,
      max_line: maxRow ? ('你的配置最高可达：' + maxRow.tier + ' ' + maxRow.name + '（' + maxRow.model.name + '）') : '当前硬件未达任何主档的最低预算 → 建议在线模型或手动放置权重',
      user_locked: userLocked, user_locked_note: ulNote, top_upgrade: topUpgrade,
      legacy_budget: curRow.tier === 't0' ? 'eco' : (curRow.tier === 't1' ? 'balanced' : 'quality'),
      budget_override: String(prefs.budget_override || 'auto'),
      monitor: monitor, generated_at: Math.floor(Date.now() / 1000)
    };
  }

  /* ---------------- 档位/上限/夹取/决策（node 可直接测） ---------------- */
  function tiersOf(plan){ return (plan && plan.tiers) || []; }
  function tierAtNo(plan, no){ var arr = tiersOf(plan), n = parseInt(no, 10); for (var i = 0; i < arr.length; i++){ if (parseInt(arr[i].no, 10) === n) return arr[i]; } return null; }
  function tierOf(plan, tid){ var arr = tiersOf(plan); for (var i = 0; i < arr.length; i++){ if (arr[i].tier === tid) return arr[i]; } return null; }
  function maxIdx(plan){ var n = parseInt(plan && plan.max_no, 10); if (!isFinite(n) || n < 0) n = 0; return Math.max(0, Math.min(3, n)); }
  function curIdx(plan){ var n = parseInt(plan && plan.current_no, 10); if (!isFinite(n) || n < 0) n = 0; return Math.max(0, Math.min(3, n)); }
  function clampNo(plan, raw){
    var n = parseInt(raw, 10); if (!isFinite(n)) n = curIdx(plan);
    n = Math.max(0, Math.min(3, n));
    var mx = maxIdx(plan);
    if (n > mx){ var t = tierAtNo(plan, n) || {}; return { no: mx, was: n, clamped: true, reason: t.lock_reason || ('第 ' + n + ' 档超出当前配置上限') }; }
    return { no: n, was: n, clamped: false, reason: '' };
  }
  function handleRange(plan, raw){
    var c = clampNo(plan, raw), t = tierAtNo(plan, c.no) || {};
    var out = { no: c.no, was: c.was, clamped: c.clamped, tier: t, save: false, msg: '', msgCls: '' };
    if (c.clamped){
      var wt = tierAtNo(plan, c.was) || {};
      out.msg = '第 ' + (wt.tier || c.was) + ' 档（' + (wt.name || '') + '）超出你的配置上限：' + (wt.lock_reason || c.reason) + ' → 已停在最高可达 ' + (t.tier || '') + '（' + (t.name || '') + '）';
      out.msgCls = 'warn';
    } else if (t.locked){
      out.msg = '🔒 ' + (t.tier || '') + ' 当前硬件不可达（瓶颈：' + bnLabel(t.bottleneck) + '）：' + (t.lock_reason || ''); out.msgCls = 'warn';
    } else if (t.tier === plan.current && plan.selected === t.tier){
      out.msg = '已是当前档位（' + t.tier + ' · ' + (t.name || '') + '）'; out.msgCls = 'mut';
    } else {
      out.save = true; out.msg = '正在保存 ' + t.tier + ' 档…'; out.msgCls = 'mut';
    }
    return out;
  }
  function pickSeg(plan, no){
    var t = tierAtNo(plan, no), c = clampNo(plan, no);
    if (!t) return { save: false, viewNo: c.no, viewLocked: 0, msg: '', msgCls: '' };
    if (t.locked){
      var mx = maxIdx(plan), mt = tierAtNo(plan, mx) || {};
      return { save: false, viewNo: t.no, viewLocked: 1,
               msg: '🔒 ' + t.tier + '「' + (t.name || '') + '」当前硬件不可达（瓶颈：' + bnLabel(t.bottleneck) + '）：' + (t.lock_reason || '') + '（你的配置最高可达 ' + (mt.tier || '') + ' ' + (mt.name || '') + '；锁定档不保存、不改当前档）',
               msgCls: 'warn' };
    }
    return { save: true, viewNo: t.no, viewLocked: 0, msg: '', msgCls: '', tier: t };
  }
  function savePatch(tierId){ return { ai_tier: tierId }; }
  function variantPatch(v){ return { ai_tier_model: v }; }
  function pluginPatch(list){ return { ai_plugins: list }; }
  function dlOf(status, pid){
    var tasks = ((status && status.downloads && status.downloads.tasks) || []);
    for (var i = 0; i < tasks.length; i++){ var t = tasks[i] || {}; if (t.pid_id === pid && t.status !== 'done') return t; }
    return null;
  }

  /* =====================================================================
   * 纯渲染：plan → HTML（整条 4 主档始终可见）
   * ===================================================================== */
  function hwLine(plan){
    var h = plan.hardware || {};
    var s = '硬件：内存 ' + fmtG(h.ram_total_gb) + 'GB（可用 ' + fmtG(h.ram_avail_gb) + 'GB）';
    s += ' · ' + (h.has_gpu ? ((h.gpu_name || 'GPU') + ' 显存 ' + fmtG(h.vram_total_gb) + 'GB（空闲 ' + fmtG(h.vram_free_gb) + 'GB）') : '无独显');
    s += ' · ' + (h.cores || '?') + ' 线程 · 模型盘可用 ' + (num(h.disk_free_gb, -1) >= 0 ? (fmtG(h.disk_free_gb) + 'GB') : '未知') + ' · 8091 网关' + (h.gateway_up ? '在线' : '离线');
    return s;
  }
  function htmlHead(plan){
    var h = '<div class="w56t-hd">';
    h += '<span class="w56t-k">AI 档位</span>';
    h += '<b class="w56t-cur" data-w56t-cur="' + esc(plan.current) + '">' + esc(plan.current_label || ('自动推荐（当前实际档）：' + plan.current)) + '</b>';
    h += '<span class="w56t-pill ' + esc(ST_CLS[plan.current_state] || 'mute') + '">' + esc(plan.current_state_label || plan.current_state || '') + '</span>';
    if (plan.selected && plan.selected !== 'auto') h += '<span class="w56t-pill ok">已选：' + esc(plan.selected) + '</span>';
    else h += '<span class="w56t-pill mute">已选：auto（自动推荐）</span>';
    if (plan.user_locked) h += '<span class="w56t-pill bad">已选档位不可达 → 已回落</span>';
    h += '<span class="w56t-max">' + esc(plan.max_line || '') + '</span>';
    h += '<span class="w56t-top">' + esc((plan.top_upgrade && plan.top_upgrade.line) || '') + '</span>';
    if (plan.user_locked && plan.user_locked_note) h += '<span class="w56t-top">' + esc(plan.user_locked_note) + '</span>';
    h += '<span class="w56t-hw">' + esc(hwLine(plan)) + '</span>';
    return h + '</div>';
  }
  function htmlRange(plan, pv){
    var mx = maxIdx(plan), mt = tierAtNo(plan, mx) || {};
    var h = '<div class="w56t-ctrl">';
    h += '<input type="range" id="bmW56tRange" class="w56t-range" min="0" max="3" step="1" value="' + esc(pv) + '" data-w56t-range="1" aria-label="AI 主档（4 档：t0 极低配 / t1 标准 / t2 高配 / t3 网关档千问四 A35B）" title="拖动 / 方向键选择主档；超过你的配置上限会自动回退">';
    h += '<div class="w56t-scale"><span>t0 极低配</span><span>t1 标准 Qwen3.5-4B</span><span>t2 高配 Qwen3.5-9B</span><span>t3 千问四 A35B（最高升级）</span></div>';
    h += '<div class="w56t-hint">拖动 / ←→ 方向键 / 点下方 4 个档位块选档；松手即保存到 AI 偏好（ai_tier）。你的配置最高可达 ' + esc(mt.tier || '') + ' ' + esc(mt.name || '') + '（' + esc(mt.model ? mt.model.name : '') + '）；更高档灰色锁定，点锁定档可看具体瓶颈（缺内存/缺显存/缺磁盘/网关离线）与升级说明。最高升级：千问四 A35B（需网关/高配）。</div>';
    return h + '</div>';
  }
  function htmlSegs(plan, pv){
    var arr = tiersOf(plan), h = '<div class="w56t-segs" role="radiogroup" aria-label="AI 主档 4 档（整条始终可见，超出硬件上限灰显锁定）">';
    arr.forEach(function(t){
      var cls = 'w56t-seg' + (t.locked ? ' locked' : '') + (t.current ? ' cur' : '') + (t.recommended ? ' rec' : '') + (parseInt(pv, 10) === parseInt(t.no, 10) ? ' pv' : '') + ' st-' + esc(t.state || '');
      var md = t.model ? (t.model.name + ' · ' + fmtG(t.model.size_gb) + 'GB') : '';
      var tip = t.locked ? ('🔒 ' + t.tier + ' ' + (t.name || '') + '：' + bnLabel(t.bottleneck) + ' — ' + (t.lock_reason || '') + '（点开看所需预算）')
        : (t.tier + ' ' + (t.name || '') + '：' + (t.state_label || '') + '（点选并保存）');
      h += '<button type="button" role="radio" aria-checked="' + (t.current ? 'true' : 'false') + '" aria-disabled="' + (t.locked ? 'true' : 'false') + '"'
        + ' class="' + cls + '" data-w56t-seg="' + esc(t.no) + '" data-w56t-tier="' + esc(t.tier) + '" title="' + esc(tip) + '">'
        + '<span class="w56t-seg-no">' + esc(t.tier) + '</span>'
        + '<span class="w56t-seg-ic">' + (t.locked ? '🔒' : esc(ST_IC[t.state] || '○')) + '</span>'
        + '<span class="w56t-seg-nm">' + esc(t.short || t.name || '') + '</span>'
        + '<span class="w56t-seg-md">' + esc(md) + '</span>'
        + (t.locked ? ('<span class="w56t-seg-bn">' + esc(bnLabel(t.bottleneck) || '不可达') + '</span>') : '')
        + '</button>';
    });
    return h + '</div>';
  }
  function htmlPrecheck(plan, t){
    var hw = plan.hardware || {}, dl = t.download || {};
    var h = '<div class="w56t-pre" data-w56t-pre="1"><span>部署前检查</span>';
    if (t.tier === 't3'){
      h += '<div class="w56t-pre-row">网关托管：本机不下载、不占本地磁盘/显存；由 8091 网关（' + esc(GATEWAY_CMD) + '）管理，面板不启停该进程</div>'
        + '<div class="w56t-pre-row">许可证：' + esc((t.model && t.model.license) || '见网关模型卡') + ' · 白名单 / 哈希 / 断点续传 / 回滚：不适用（外部网关）</div>';
      return h + '</div>';
    }
    var sha = String(dl.sha256 || '');
    var host = dl.host || '';
    var needGb = num(dl.bytes) > 0 ? (num(dl.bytes) / 1073741824) : num(t.model && t.model.size_gb);
    var freeGb = num(hw.disk_free_gb, -1);
    var diskOk = freeGb < 0 || freeGb >= needGb + 0.5;
    h += '<div class="w56t-pre-row">白名单：' + (dl.whitelisted ? ('✓ ' + esc(host || '已登记源') + '（仅白名单域名/仓库可自动下载）') : '✗ 未登记已验证下载源 → 需手动放置权重') + (dl.repo ? (' · 仓库 ' + esc(dl.repo)) : '') + '</div>';
    h += '<div class="w56t-pre-row">哈希：' + (sha ? ('sha256 ' + esc(sha.slice(0, 16)) + '…（下载后按 sha256 + 字节数校验，不符丢弃 .part）') : '未登记（不自动下载）') + '</div>';
    h += '<div class="w56t-pre-row">磁盘检查：需 ' + esc(fmtG(needGb + 0.5)) + ' GB（权重 ' + esc(fmtG(needGb)) + ' GB + 余量 0.5GB）/ 模型盘可用 ' + (freeGb >= 0 ? (esc(fmtG(freeGb)) + ' GB ' + (diskOk ? '✓' : '✗ 不足')) : '未知') + '</div>';
    h += '<div class="w56t-pre-row">断点续传：可复制 curl -C - 命令续传；面板后台下载失败会丢弃 .part 临时文件（不覆盖已有权重）</div>';
    h += '<div class="w56t-pre-row">失败回滚：sha256/字节校验失败 → 丢弃临时文件、不改动已有权重与偏好</div>';
    h += '<div class="w56t-pre-row">白名单端口：' + esc(t.model.port || '—') + '（仅自管登记 PID，不结束未知进程） · 许可证：' + esc((t.model && t.model.license) || dl.license || '—') + '</div>';
    return h + '</div>';
  }
  function detailActs(plan, t, ui){
    var pid = t.model_id || '', h = '', act = (ui && ui.act) || {};
    if (t.locked){
      h += '<button type="button" class="w56t-btn" disabled>🔒 当前硬件不可达（不可选）</button>';
      return h;
    }
    if (t.state === 'running'){
      h += '<button type="button" class="w56t-btn" disabled>✓ 已运行</button>';
    } else if (t.state === 'downloaded'){
      h += '<button type="button" class="w56t-btn pri' + (act[pid] ? ' busy' : '') + '" data-w56t-act="deploy" data-w56t-pid="' + esc(pid) + '"' + (act[pid] ? ' disabled' : '') + '>' + (act[pid] === 'deploy' ? '正在启动…' : '一键启动该模型') + '</button>';
    } else if (t.state === 'not_downloaded'){
      h += '<button type="button" class="w56t-btn pri' + (act[pid] ? ' busy' : '') + '" data-w56t-act="ensure" data-w56t-pid="' + esc(pid) + '"' + (act[pid] ? ' disabled' : '') + '>' + (act[pid] === 'ensure' ? '正在提交…' : ('一键下载并部署（' + fmtMB((t.model && t.model.size_gb) || 0) + '）')) + '</button>';
      if (t.download && t.download.hint) h += '<button type="button" class="w56t-btn" data-w56t-act="copydl" data-w56t-tier="' + esc(t.tier) + '">复制下载命令</button>';
    } else if (t.state === 'missing'){
      h += '<button type="button" class="w56t-btn" disabled>需手动放置权重</button>';
      if (t.download && t.download.hint) h += '<button type="button" class="w56t-btn" data-w56t-act="copydl" data-w56t-tier="' + esc(t.tier) + '">复制下载命令</button>';
    } else if (t.state === 'need_gateway'){
      h += '<button type="button" class="w56t-btn pri" data-w56t-act="copygw">复制 8091 网关启动命令</button>';
    }
    if (pid && t.tier !== 't3' && t.state !== 'not_downloaded' && t.state !== 'missing'){
      h += '<button type="button" class="w56t-btn" data-w56t-act="test" data-w56t-pid="' + esc(pid) + '">测试连接</button>';
    }
    if (!t.current){
      h += '<button type="button" class="w56t-btn' + (t.state === 'not_downloaded' || t.state === 'downloaded' ? '' : ' pri') + '" data-w56t-act="use" data-w56t-tier="' + esc(t.tier) + '">使用 ' + esc(t.tier) + ' 并保存</button>';
    } else {
      h += '<span class="w56t-pill ok">当前档</span>';
    }
    return h;
  }
  function htmlVariantBar(plan, t, ui){
    if (t.tier !== 't0') return '';
    var cur = t.active_variant || '0.8b';
    var pref = (plan.selected_model || 'auto');
    var h = '<div class="w56t-var" data-w56t-var="1"><span class="w56t-mut">t0 变体（8GB 机默认 0.8B 只读兜底；16GB 机默认 2B；可手选）：</span>';
    [['auto', '自动（按内存）'], ['0.8b', '0.8B 只读兜底'], ['2b', '2B 轻量']].forEach(function(x){
      var on = (x[0] === 'auto' && pref === 'auto' && cur === (num(plan.hardware && plan.hardware.ram_total_gb) >= 16 ? '2b' : '0.8b')) || (x[0] !== 'auto' && (pref === x[0] || (pref === 'auto' && cur === x[0])));
      h += '<button type="button" class="w56t-vbtn' + (on ? ' on' : '') + '" data-w56t-act="variant" data-w56t-model="' + x[0] + '">' + esc(x[1]) + (on ? ' ✓' : '') + '</button>';
    });
    h += '</div>';
    return h;
  }
  function htmlDetail(plan, t, ui){
    if (!t) return '<div class="w56t-detail"><div class="w56t-mut">暂无档位数据</div></div>';
    ui = ui || {};
    var m = t.model || {}, b = t.budget || {}, c = t.caps || {}, n = t.need || {};
    var pv = parseInt(ui.preview, 10);
    var h = '<div class="w56t-detail" data-w56t-detail="' + esc(t.tier) + '" data-w56t-locked="' + (t.locked ? '1' : '0') + '">';
    h += '<div class="w56t-d-hd"><span class="w56t-d-no">' + esc(t.tier) + '</span><b>' + esc(t.title || t.name || '') + '</b>'
      + '<span class="w56t-pill ' + esc(ST_CLS[t.state] || 'mute') + '">' + esc(t.state_label || t.state || '') + '</span>'
      + (t.current ? '<span class="w56t-pill ok">当前档</span>' : '')
      + (t.recommended ? '<span class="w56t-pill mute">自动推荐</span>' : '')
      + (t.selected ? '<span class="w56t-pill ok">已选</span>' : '')
      + (t.locked ? '<span class="w56t-pill mute">🔒 锁定（' + esc(bnLabel(t.bottleneck)) + '）</span>' : '')
      + (ui.previewLocked ? '<span class="w56t-pill warn">仅预览锁定原因（未保存）</span>' : (isFinite(pv) && pv !== curIdx(plan) ? '<span class="w56t-pill warn">预览中（松手/点保存生效）</span>' : ''))
      + '</div>';
    if (t.locked){
      var hw = plan.hardware || {};
      h += '<div class="w56t-lock" data-w56t-lock="1">🔒 不可达 · 瓶颈＝' + esc(bnLabel(t.bottleneck) || '硬件不足') + '：' + esc(t.lock_reason || '')
        + '<br>需要：可用内存 ≥' + esc(fmtG(n.ram_gb || t.need_ram_gb || 0)) + 'GB · 显存 ≥' + esc(fmtG(n.vram_gb || t.need_vram_gb || 0)) + 'GB · 磁盘 ' + esc(fmtG(n.disk_gb || t.need_disk_gb || b.disk_gb || 0)) + 'GB'
        + (n.threads ? (' · 线程 ≥' + esc(n.threads)) : '')
        + '<br>当前：可用内存 ' + esc(fmtG(hw.ram_avail_gb)) + 'GB（总 ' + esc(fmtG(hw.ram_total_gb)) + 'GB）· ' + (hw.has_gpu ? ('显存 ' + esc(fmtG(hw.vram_total_gb)) + 'GB（空闲 ' + esc(fmtG(hw.vram_free_gb)) + 'GB）') : '无独显') + ' · 模型盘可用 ' + (num(hw.disk_free_gb, -1) >= 0 ? (esc(fmtG(hw.disk_free_gb)) + 'GB') : '未知')
        + '<br>升级 / 在线替代：' + esc(t.upgrade_tip || '') + (t.online_alt ? ('；' + t.online_alt) : '') + '</div>';
    }
    h += '<div class="w56t-grid">';
    h += '<div class="w56t-cell"><span>模型 / 大小 / 量化 / 来源</span><b>' + esc(m.name || '') + '</b> · ' + esc(m.params || '') + ' · ' + esc(m.quant || '') + ' · ' + (num(m.size_gb) > 0 ? esc(fmtMB(m.size_gb)) : '外部网关（不占本地磁盘）')
      + '<br>来源：' + esc(m.source_label || (m.source === 'external_gateway' ? '外部网关' : '本地')) + (m.port ? (' · 端口 :' + esc(m.port)) : '') + (m.file ? ('<br>文件：' + esc(m.file)) : '') + (m.license ? (' · 许可证 ' + esc(m.license)) : '') + '</div>';
    h += '<div class="w56t-cell"><span>能力 · 对话 / MCP</span>' + esc(c.console || '') + '</div>';
    h += '<div class="w56t-cell"><span>能力 · 字幕 / 歌词工作流</span>' + esc(c.lyric || '') + '<br>' + esc(c.workflow || '') + '</div>';
    var formula = b.formula || ('权重' + fmtG(b.weights_gb) + '+KV' + fmtG(b.kv_gb) + '+运行时' + fmtG(b.runtime_gb) + '+应用预留' + fmtG(b.app_reserve_gb) + '+并发余量' + fmtG(b.concurrency_gb) + '=' + fmtG(b.total_gb) + 'GB');
    h += '<div class="w56t-cell w56t-budget"><span>真实运行预算（权重+KV+运行时+应用预留+并发余量）</span><b>' + esc(formula) + '</b>'
      + '<br>内存：需可用 ' + esc(fmtG(b.min_ram_gb)) + 'GB（总内存 ≥' + esc(fmtG(b.min_total_ram_gb)) + 'GB · 推荐 ' + esc(fmtG(b.rec_ram_gb)) + 'GB） · 显存：' + esc(fmtG(b.min_vram_gb)) + 'GB'
      + ' · 磁盘：' + esc(fmtG(b.disk_gb)) + 'GB · 后端：' + esc((b.backend || []).join(' / ') || '—') + ' · 上下文 ' + esc(b.context || 0)
      + '<br>速度：' + esc(b.speed || m.speed || '') + (m.role_long ? ('<br>' + esc(m.role_long)) : '') + '</div>';
    h += '<div class="w56t-cell w56t-ev"><span>实测依据</span>' + esc(t.evidence || '') + '</div>';
    h += '</div>';
    h += htmlVariantBar(plan, t, ui);
    if (!t.locked) h += htmlPrecheck(plan, t);
    if (!t.locked && t.online_alt) h += '<div class="w56t-mut">在线替代：' + esc(t.online_alt) + '</div>';
    h += '<div class="w56t-acts">' + detailActs(plan, t, ui) + '</div>';
    h += '<div class="w56t-msg' + (ui.msgCls ? (' ' + esc(ui.msgCls)) : '') + '" data-w56t-msg="1">' + esc(ui.msg || '') + '</div>';
    return h + '</div>';
  }
  function htmlPlugins(plan, ui){
    var h = '<div class="w56t-plug-hd">插件（高级可选；不进默认路由；标注实验/可选 → 由能力路由按任务显式启用；当前启用：' + ((plan.selected_plugins || []).length ? esc((plan.selected_plugins || []).join(', ')) : '无') + '）</div><div class="w56t-plugs">';
    (plan.plugins || []).forEach(function(p){
      h += '<div class="w56t-plug' + (p.enabled ? ' on' : '') + '" data-w56t-plug="' + esc(p.id) + '">'
        + '<div class="w56t-plug-t"><b>' + esc(p.label || p.name || '') + '</b><span class="w56t-plug-id">' + esc(p.id) + '</span>'
        + '<span class="w56t-pill warn">' + esc(p.tag || '实验 / 可选') + '</span>'
        + '<span class="w56t-pill ' + esc(ST_CLS[p.state] || 'mute') + '">' + esc(p.state_label || p.state || '') + '</span>'
        + (p.enabled ? '<span class="w56t-pill ok">已启用（仅记偏好）</span>' : '') + '</div>'
        + '<div class="w56t-plug-meta">' + esc(p.role || '') + ' · ' + esc(p.params || '') + ' · ' + esc(p.quant || '') + ' · ' + esc(fmtMB2(p.size_gb)) + ' · 许可证 ' + esc(p.license || '—') + ' · 端口 :' + esc(p.port || '—')
        + ' · 预算 ' + esc((p.budget && p.budget.formula) || '') + ' · 速度 ' + esc(p.speed || '—') + '</div>'
        + '<div class="w56t-plug-note">' + esc(p.note || '') + (p.caps ? ('<br>对话/MCP：' + esc(p.caps.console || '') + '；歌词/字幕：' + esc(p.caps.lyric || '') + ' ' + esc(p.caps.workflow || '')) : '') + '</div>'
        + '<div class="w56t-acts"><button type="button" class="w56t-btn' + (p.enabled ? '' : ' pri') + '" data-w56t-act="plug" data-w56t-plug="' + esc(p.id) + '">' + (p.enabled ? '停用插件' : '启用插件（实验）') + '</button>'
        + '<span class="w56t-mut">不进入默认路由；如需使用，能力路由需按任务显式指定（need_vision / lyric_rerank 等）</span></div>'
        + '</div>';
    });
    h += '</div>';
    // 旧 8 刻度实验入口（默认折叠）
    h += '<details class="w56t-legacy" data-w56t-legacy="1"><summary>旧 8 刻度实验入口（已折叠 · 仅映射到 4 主档/插件，不占主界面）</summary><div class="w56t-l8">';
    (LEGACY8 || []).forEach(function(x){
      var isMain = /^t\d$/.test(x.maps_to || '');
      h += '<div class="w56t-l8-row" data-w56t-l8="' + esc(x.id) + '"><span>' + esc(x.no) + '. ' + esc(x.label) + '</span><span class="w56t-l8-map">→ ' + esc(x.maps_label || x.maps_to) + '</span>'
        + (isMain ? ('<button type="button" class="w56t-btn" data-w56t-act="use" data-w56t-tier="' + esc(x.maps_to) + '">切到 ' + esc(x.maps_to) + '</button>') : '<span class="w56t-pill mute">插件</span>')
        + '</div>';
    });
    h += '</div></details>';
    return h;
  }
  function htmlAdvanced(plan, ui){
    ui = ui || {};
    return '<details class="w56t-adv" data-w56t-adv="1"' + (ui.advanced ? ' open' : '') + '>'
      + '<summary>高级模式 · 插件 / 实验选项（4 个插件：lyric_rerank / json_fallback / multimodal / tiny_readonly；默认折叠，不占主视图）</summary>'
      + htmlPlugins(plan, ui) + '</details>';
  }
  function htmlFoot(plan, ui){
    ui = ui || {};
    var mon = plan.monitor || {}, st = ui.status || {}, h = '<div class="w56t-foot">';
    h += '<div class="w56t-acts">'
      + '<button type="button" class="w56t-btn" data-w56t-act="auto">恢复自动推荐（' + esc(plan.recommended) + '）</button>'
      + '<button type="button" class="w56t-btn" data-w56t-act="quickdeploy">一键部署当前档</button>'
      + '<button type="button" class="w56t-btn" data-w56t-act="refresh">重新读取状态</button>'
      + '<span class="w56t-pill mute">路由：主档 provider 优先 · 不可用回落</span></div>';
    h += '<div class="w56t-mon">监控（当前实际档 ' + esc(plan.current) + '）：' + esc(mon.label || '—') + ' · ' + esc(mon.state_label || '—') + ' · 端口 :' + esc(mon.port || '—') + ' ' + (mon.port_up ? '在监听' : '未监听')
      + ' · 可用性 ' + (mon.available ? '可用' : '待启动') + ' · 预计速度 ' + esc(mon.est_latency || '—') + ' · 最近使用 ' + esc(fmtTime(mon.last_used_at)) + '</div>';
    if (ui.route){
      h += '<div class="w56t-mon" data-w56t-route="1">路由结果（POST /api/ai/route）：provider_id=' + esc(ui.route.provider_id || '—') + ' · tier=' + esc(ui.route.tier || '—')
        + ' · 回退：' + esc((ui.route.fallback || []).join(' → ') || '无') + ' · 原因：' + esc(ui.route.reason || '') + '</div>';
    }
    var pvT = tierAtNo(plan, ui.preview) || tierAtNo(plan, curIdx(plan)) || {};
    var dl = dlOf(st, pvT.model_id);
    if (dl){
      var pct = (dl.percent != null ? dl.percent : 0);
      h += '<div class="w56t-dl">⬇ 后台下载 ' + esc(dl.file || dl.pid_id || '') + '：' + esc(pct) + '%（' + esc(fmtMB(num(dl.bytes_done) / 1073741824)) + ' / ' + esc(fmtMB(num(dl.bytes_total) / 1073741824)) + '）· 不阻塞，完成后自动启动部署</div>';
    }
    h += '<div class="w56t-mut">自动推荐依据：' + esc(plan.recommended_reason || '') + '</div>';
    var srcLabel = Q.src === 'contract' ? '契约 API（GET /api/hardware · /api/models/catalog · /api/models/status）' : (Q.src === 'fallback' ? '降级：GET /api/ai_ability/status.ai_tier（契约 API 未就绪）' : (Q.src === 'mock' ? '本地 mock（测试）' : '—'));
    h += '<div class="w56t-mut" data-w56t-src="' + esc(Q.src || '') + '">数据源：' + esc(srcLabel) + ' · 保存：ai_ability_prefs.json 的 ai_tier / ai_tier_model / ai_plugins（兼容旧预算：t0→eco / t1→balanced / t2·t3→quality；手动点旧预算按钮会把 ai_tier 复位 auto）· 上次本机保存：' + esc(Q.lastLs || '—') + '</div>';
    return h + '</div>';
  }
  function html(plan, ui){
    ui = ui || {};
    if (!plan || plan.ok === false) return '<div class="w56t-card"><div class="w56t-hd"><span class="w56t-k">AI 档位</span><b class="w56t-cur">档位数据不可用</b></div><div class="w56t-lock">' + esc((plan && plan.error) || Q.err || '后端未返回档位数据（需 W56-A 契约 API 或 ai_ability_api aiab-2.2）') + '</div></div>';
    var pv = parseInt(ui.preview, 10); if (!isFinite(pv)) pv = curIdx(plan);
    var t = tierAtNo(plan, pv) || tierAtNo(plan, curIdx(plan));
    return '<div class="w56t-card" data-w56t-card="1" data-w56t-cur="' + esc(plan.current) + '" data-w56t-max="' + esc(maxIdx(plan)) + '">'
      + htmlHead(plan) + htmlRange(plan, pv) + htmlSegs(plan, pv) + htmlDetail(plan, t, ui) + htmlAdvanced(plan, ui) + htmlFoot(plan, ui) + '</div>';
  }

  /* ---------------- 组注册 / 条目挂载（与千问块同模式；不改其它条目） ---------------- */
  function injectGroup(){
    try{
      if (!G || !G.subs) return false;
      for (var i = 0; i < G.subs.length; i++){
        var s0 = G.subs[i]; if (!s0 || !s0.secs) continue;
        for (var j = 0; j < s0.secs.length; j++){ if (s0.secs[j] && s0.secs[j].id === SEC_ID) return true; }
      }
      for (var k = 0; k < G.subs.length; k++){
        var sub = G.subs[k]; if (!sub || !sub.secs) continue;
        if (sub.id === 'rec'){
          var idx = -1;
          for (var m = 0; m < sub.secs.length; m++){ if (sub.secs[m] && sub.secs[m].id === 'ai-rec-main'){ idx = m; break; } }
          if (idx >= 0) sub.secs.splice(idx, 0, TIER_SEC); else sub.secs.unshift(TIER_SEC);
          return true;
        }
      }
      G.subs[0].secs.unshift(TIER_SEC);
      return true;
    }catch(e){ err('inject:' + (e && e.message || e)); return false; }
  }
  function ensureItem(){
    var root = byId('bmS2Root'); if (!root) return null;
    var pane = root.querySelector('[data-bm-s2-pane="ai"]'); if (!pane) return null;
    var el = pane.querySelector('.bmS2-item[data-bm-s2-uid="' + ITEM_U + '"]');
    if (!el){
      var wrap = pane.querySelector('.bmS2-sec[data-bm-s2-sec="' + SEC_ID + '"] .bmS2-items');
      if (!wrap) wrap = pane.querySelector('.bmS2-sec[data-bm-s2-sec="ai-rec-main"] .bmS2-items');
      if (!wrap) wrap = pane.querySelector('.bmS2-sec .bmS2-items');
      if (!wrap) return null;
      var d = document.createElement('div');
      d.className = 'bmS2-item'; d.setAttribute('data-bm-s2-uid', ITEM_U); d.setAttribute('data-bm-s2-sec', SEC_ID);
      d.innerHTML = '<div class="bmS2-it-h"><span class="bmS2-it-t">' + esc(TIER_ITEM.t) + '</span><span class="bmS2-badge b-live">真实控件</span></div><div class="bmS2-it-hint">' + esc(TIER_ITEM.h) + '</div>';
      wrap.insertBefore(d, wrap.firstChild);
      el = d;
    }
    if (el && !el.querySelector('.aiab-body')){
      var b = document.createElement('div'); b.className = 'aiab-body'; b.setAttribute('data-aiab-item', ITEM_U); el.appendChild(b);
    }
    if (el) el.setAttribute('data-aiab', '1');
    return el;
  }

  /* ---------------- 网络 ---------------- */
  function getJsonOpt(url){
    try{
      return fetch(url, { cache: 'no-store', credentials: 'same-origin' }).then(function(r){
        if (!r || !r.ok) return null;
        return r.json().then(function(j){ return j; }, function(){ return null; });
      }).catch(function(){ return null; });
    }catch(e){ return Promise.resolve(null); }
  }
  function postJson(url, body){
    try{
      return fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) }).then(function(r){
        if (!r || !r.ok) return { ok: false, error: 'HTTP ' + (r ? r.status : '?') };
        return r.json().catch(function(){ return { ok: false, error: 'bad_json' }; });
      }).catch(function(e){ return { ok: false, error: '请求失败：' + (e && e.message || e) }; });
    }catch(e){ return Promise.resolve({ ok: false, error: '请求失败：' + (e && e.message || e) }); }
  }
  function autoEnsureAfterDownload(st){
    if (!Q.plan) return;
    var tasks = ((st && st.downloads && st.downloads.tasks) || []);
    tasks.forEach(function(t){
      if (!t || t.status !== 'done' || !t.pid_id) return;
      var arr = tiersOf(Q.plan), hit = null;
      for (var i = 0; i < arr.length; i++){ if (arr[i].model_id === t.pid_id || arr[i].pid === t.pid_id) hit = arr[i]; }
      if (!hit || Q.ensured[hit.model_id]) return;
      Q.ensured[hit.model_id] = 1;
      Q.msg = '⬇ ' + (t.file || hit.model_id) + ' 下载并校验完成 → 正在自动启动…'; Q.msgCls = 'ok';
      postJson('/api/ai_ability/model_action', { id: hit.model_id, action: 'ensure' }).then(function(j){
        Q.msg = (j && j.ok ? '✓ ' : '✗ ') + '下载完成，启动结果：' + ((j && (j.note || j.error)) || '无响应'); Q.msgCls = (j && j.ok ? 'ok' : 'bad');
        setTimeout(function(){ refresh(true); }, 1500);
        renderDom(true);
      });
    });
  }
  function applyRes(res, doRender){
    var hw = res[0], cat = res[1], st = res[2], ab = res[3];
    Q.at = Date.now();
    var gotContract = !!(hw && cat && st && hw.ok !== false && cat.ok !== false && st.ok !== false && (cat.tiers || []).length);
    if (gotContract){
      try{
        Q.plan = buildPlanFromContract(hw, cat, st, (ab && ab.ok !== false) ? ab : null);
        Q.raw = { hw: hw, cat: cat, st: st, ab: ab }; Q.src = 'contract'; Q.err = '';
      }catch(e){ Q.err = '契约数据解析失败：' + (e && e.message || e); Q.plan = null; }
    }
    if (!Q.plan && ab && ab.ok && ab.ai_tier && ab.ai_tier.ok){
      Q.plan = ab.ai_tier; Q.raw = { ab: ab }; Q.src = 'fallback'; Q.err = '';
    }
    if (!Q.plan && !Q.err){
      Q.err = 'AI 档位数据不可用：契约 API（/api/hardware、/api/models/catalog、/api/models/status）与 /api/ai_ability/status 均未返回';
    }
    if (Q.plan){
      if (!Q.dragging && !Q.previewLocked) Q.preview = curIdx(Q.plan);
      if (Q.previewLocked && Q.preview == null) Q.preview = curIdx(Q.plan);
      if (!Q.previewLocked && Q.preview > maxIdx(Q.plan)) Q.preview = maxIdx(Q.plan);
      autoEnsureAfterDownload(ab);
      renderDom(true);
    } else if (doRender !== false){
      renderDom(true);
    }
  }
  function refresh(force){
    if (Q.busyFetch) return;
    if (!force && Q.plan && (Date.now() - Q.at) < 4500){ renderDom(); return; }
    Q.busyFetch = true;
    Promise.all([
      getJsonOpt('/api/hardware'),
      getJsonOpt('/api/models/catalog'),
      getJsonOpt('/api/models/status'),
      getJsonOpt('/api/ai_ability/status')
    ]).then(function(res){
      Q.busyFetch = false;
      applyRes(res, true);
    }, function(e){
      Q.busyFetch = false;
      Q.err = 'AI 档位数据读取失败：' + (e && e.message || e);
      renderDom(true);
    });
  }

  /* ---------------- 渲染到 DOM ---------------- */
  function uiState(){
    return { preview: Q.preview, previewLocked: Q.previewLocked, msg: Q.msg, msgCls: Q.msgCls, act: Q.act,
             status: (Q.raw && Q.raw.ab) || null, advanced: Q.advanced, route: Q.route };
  }
  function renderDom(force){
    var el = ensureItem(); if (!el) return;
    var body = el.querySelector('.aiab-body'); if (!body) return;
    try{ if (!Q.lastLs){ var raw = localStorage.getItem(LS_KEY); if (raw){ var d = JSON.parse(raw); if (d && d.ai_tier) Q.lastLs = String(d.ai_tier) + (d.at ? (' @ ' + fmtTime(d.at / 1000)) : ''); } } }catch(e){}
    var h;
    if (!Q.plan){
      h = '<div class="w56t-card"><div class="w56t-hd"><span class="w56t-k">AI 档位</span><b class="w56t-cur">正在读取档位数据…</b></div>'
        + (Q.err ? ('<div class="w56t-lock">' + esc(Q.err) + '</div>') : '') + '</div>';
    } else {
      h = html(Q.plan, uiState());
      if (Q.err) h = h.replace('<div class="w56t-card"', '<div class="w56t-card" data-w56t-err="1"');
    }
    if (!force && body.__sig === h) return;
    body.__sig = h;
    body.innerHTML = h;
  }
  function updateDetailDom(){
    var el = ensureItem(); if (!el) return;
    var body = el.querySelector('.aiab-body'); if (!body || !Q.plan) return;
    var t = tierAtNo(Q.plan, Q.preview) || tierAtNo(Q.plan, curIdx(Q.plan));
    var d = body.querySelector('.w56t-detail');
    if (d && t) d.innerHTML = htmlDetail(Q.plan, t, uiState());
    var segs = body.querySelectorAll ? body.querySelectorAll('.w56t-seg') : [];
    for (var i = 0; i < segs.length; i++){
      var no = parseInt(segs[i].getAttribute('data-w56t-seg'), 10);
      var cls = segs[i].className || '';
      if (parseInt(Q.preview, 10) === no){ if (cls.indexOf(' pv') < 0) segs[i].className = cls + ' pv'; }
      else { segs[i].className = cls.replace(/\s*pv/g, ''); }
    }
    var card = body.querySelector('.w56t-card'); if (card) card.__sig = '';
    body.__sig = '';
  }

  /* ---------------- 动作 ---------------- */
  function lsSave(tierId){
    try{ localStorage.setItem(LS_KEY, JSON.stringify({ ai_tier: tierId, at: Date.now() })); Q.lastLs = tierId + ' @ ' + fmtTime(Date.now() / 1000); }catch(e){}
  }
  function routePreview(){
    if (!Q.plan) return Promise.resolve(null);
    var gw = !!(Q.plan.hardware && Q.plan.hardware.gateway_up);
    var body = { task: 'console_route', need_json: true, need_vision: false, lang: 'auto', context_tokens: 4096, speed_pref: 'balanced', budget: 'auto', allow_gateway: gw };
    return postJson('/api/ai/route', body).then(function(r){
      if (r && r.ok){
        Q.route = { provider_id: r.provider_id || '', tier: r.tier || '', fallback: (r.fallback || []).map(function(x){ return (x && x.tier) || x; }), reason: r.reason || '' };
      } else { Q.route = null; }
      return Q.route;
    });
  }
  function commitTier(tierId, no){
    if (Q.busy) return;
    Q.busy = true;
    Q.msg = '正在保存 ' + tierId + (no != null ? ('（第 ' + no + ' 档）') : '') + '…'; Q.msgCls = 'mut';
    renderDom(true);
    postJson('/api/ai_ability/prefs', savePatch(tierId)).then(function(j){
      Q.busy = false;
      if (j && j.ok){
        lsSave(tierId);
        var t = tierId === 'auto' ? (tierOf(Q.plan, Q.plan.recommended) || {}) : (tierOf(Q.plan, tierId) || {});
        var extra = '';
        if (t.state === 'not_downloaded') extra = ' · 该档模型未部署：点下方「一键下载并部署」（白名单后台下载，不阻塞）';
        else if (t.state === 'downloaded') extra = ' · 该档模型已下载未启动：点「一键启动该模型」（首次使用也会按需自动加载）';
        else if (t.state === 'need_gateway') extra = ' · 需启动 8091 外部网关（复制网关启动命令到桌面执行），或用在线替代';
        Q.msg = tierId === 'auto'
          ? '✓ 已恢复自动推荐（按当前硬件/可达档自动选档）'
          : ('✓ 已保存 ' + tierId + '（' + (t.name || tierId) + ' · ' + ((t.model && t.model.name) || '') + '）' + extra);
        Q.msgCls = 'ok';
        toast(tierId === 'auto' ? 'AI 档位：已恢复自动推荐' : ('AI 档位已切换：' + tierId));
        Q.at = 0; Q.previewLocked = 0; Q.preview = t.no != null ? parseInt(t.no, 10) : curIdx(Q.plan);
        routePreview().then(function(){ refresh(true); });
        try{ if (window.__bmAiAbility && window.__bmAiAbility.refresh) window.__bmAiAbility.refresh(true, false); }catch(e){}
        try{ if (window.__bmAiPanelV2 && window.__bmAiPanelV2.refresh) window.__bmAiPanelV2.refresh(true); }catch(e){}
      } else {
        Q.msg = '✗ 保存失败：' + ((j && (j.error || j.note)) || '未知错误') + (j && j.max_label ? ('（你的配置最高可达 ' + j.max_label + '）') : '');
        Q.msgCls = 'bad';
        toast('保存档位失败');
        Q.previewLocked = 0;
        refresh(true);
      }
      renderDom(true);
    });
  }
  function commitModel(model){
    if (Q.busy) return;
    Q.busy = true;
    postJson('/api/ai_ability/prefs', variantPatch(model)).then(function(j){
      Q.busy = false;
      if (j && j.ok){
        Q.msg = '✓ 已保存 t0 变体偏好：' + model + (model === 'auto' ? '（8GB 机默认 0.8B / 16GB 机默认 2B）' : '') + '（需 t0 为主档时生效；若当前主档不是 t0 可点 t0 档保存）';
        Q.msgCls = 'ok';
        Q.at = 0; refresh(true);
      } else {
        Q.msg = '✗ 变体保存失败：' + ((j && (j.error || j.note)) || '未知错误'); Q.msgCls = 'bad';
        renderDom(true);
      }
    });
  }
  function commitPlugins(list){
    if (Q.busy) return;
    Q.busy = true;
    postJson('/api/ai_ability/prefs', pluginPatch(list)).then(function(j){
      Q.busy = false;
      if (j && j.ok){
        Q.msg = '✓ 已保存插件偏好（ai_plugins=' + (list.length ? list.join(', ') : '无') + '）· 插件不进默认路由，仅记录偏好由能力路由按任务显式启用';
        Q.msgCls = 'ok'; Q.at = 0; refresh(true);
      } else {
        Q.msg = '✗ 插件偏好保存失败：' + ((j && (j.error || j.note)) || '未知错误'); Q.msgCls = 'bad';
        renderDom(true);
      }
    });
  }
  function fmtAct(j, act){
    if (!j) return { msg: '✗ 无响应', cls: 'bad' };
    if (j.ok){
      if (j.downloading) return { msg: '⬇ 已启动后台下载：' + (j.note || '（白名单校验源，不阻塞 UI；进度看下方）'), cls: 'ok' };
      return { msg: '✓ ' + (j.note || (act === 'test' ? '连接正常' : (act === 'deploy' ? '已启动' : (act === 'ensure' ? '已就绪' : (act === 'quickdeploy' ? '已提交部署' : '完成'))))), cls: 'ok' };
    }
    var parts = ['✗ ' + (j.note || j.error || '操作未完成')];
    if (j.reason && j.reason !== 'bad_action') parts.push('原因码：' + j.reason);
    if (j.hint && j.manual_required) parts.push('已给出引导命令（可用「复制下载命令」/桌面执行）');
    return { msg: parts.join(' · '), cls: 'warn' };
  }
  function startDLPoll(){
    if (Q.dlTimer) return;
    var t0 = Date.now();
    Q.dlTimer = setInterval(function(){
      if (Date.now() - t0 > 180000 || !Q.plan){ try{ clearInterval(Q.dlTimer); }catch(e){} Q.dlTimer = null; return; }
      refresh(true);
      var arr = tiersOf(Q.plan), anyDl = false;
      var stt = (Q.raw && Q.raw.ab) || null;
      for (var i = 0; i < arr.length; i++){ if (dlOf(stt, arr[i].model_id)) anyDl = true; }
      if (!anyDl && Date.now() - t0 > 2500){ try{ clearInterval(Q.dlTimer); }catch(e2){} Q.dlTimer = null; }
    }, 1300);
  }
  function startModel(pid, action, actName){
    if (!pid || Q.act[pid]) return;
    Q.act[pid] = actName || action;
    Q.msg = (action === 'test' ? '正在测试连接…' : (action === 'deploy' ? '正在启动 llama-server…' : '正在确保模型可用（磁盘检查 → 缺文件后台下载；已下载 → 启动）…'));
    Q.msgCls = 'mut';
    renderDom(true);
    postJson('/api/ai_ability/model_action', { id: pid, action: action }).then(function(j){
      Q.act[pid] = '';
      if (j && j.reason === 'bad_action'){
        // 兼容旧后端（无 ensure）：回退到 /api/assistant/ensure_provider（仅启动、不下载）
        postJson('/api/assistant/ensure_provider', { provider: pid }).then(function(j2){
          var r = (j2 && j2.ok) ? { msg: '✓ 已请求启动（旧后端无 ensure，已回退 /api/assistant/ensure_provider）：' + (j2.note || j2.state || 'starting'), cls: 'ok' }
            : { msg: '✗ 该模型未部署且当前后端无 ensure：请复制下载命令（curl -C -）放置权重后再启动 · ' + ((j2 && (j2.error || j2.note)) || ''), cls: 'warn' };
          Q.msg = r.msg; Q.msgCls = r.cls;
          if (j2 && j2.ok) setTimeout(function(){ refresh(true); }, 1600);
          renderDom(true);
        });
        return;
      }
      var r = fmtAct(j, action);
      Q.msg = r.msg; Q.msgCls = r.cls;
      if (j && j.ok && action === 'ensure' && j.downloading) startDLPoll();
      if (j && j.ok && (action === 'deploy' || action === 'ensure')) setTimeout(function(){ refresh(true); }, 1600);
      renderDom(true);
    });
  }
  function doQuickDeploy(){
    if (Q.busy) return;
    Q.busy = true;
    Q.msg = '正在提交「一键部署当前档」（deploy_recommended，白名单后台下载/启动，不阻塞）…'; Q.msgCls = 'mut';
    renderDom(true);
    postJson('/api/ai_ability/deploy_recommended', { start: 'primary', allow_download: true }).then(function(j){
      Q.busy = false;
      if (j && j.ok){
        Q.msg = '✓ ' + (j.note || '已提交部署'); Q.msgCls = 'ok';
        if ((j.downloads || []).length) startDLPoll();
        setTimeout(function(){ refresh(true); }, 1600);
      } else {
        Q.msg = '✗ 一键部署失败：' + ((j && (j.error || j.note)) || '未知错误'); Q.msgCls = 'bad';
      }
      renderDom(true);
    });
  }
  function doAct(act, el){
    var pid = el ? (el.getAttribute('data-w56t-pid') || '') : '';
    var tid = el ? (el.getAttribute('data-w56t-tier') || '') : '';
    var mdl = el ? (el.getAttribute('data-w56t-model') || '') : '';
    var plg = el ? (el.getAttribute('data-w56t-plug') || '') : '';
    if (act === 'refresh'){ Q.at = 0; refresh(true); return; }
    if (act === 'auto'){
      var recRow = Q.plan ? tierOf(Q.plan, Q.plan.recommended) : null;
      commitTier('auto', recRow ? recRow.no : null); return;
    }
    if (act === 'use'){ var tt = tierOf(Q.plan, tid); if (tt) commitTier(tt.tier, tt.no); return; }
    if (act === 'variant'){ commitModel(mdl || 'auto'); return; }
    if (act === 'plug'){
      if (!Q.plan) return;
      var cur = (Q.plan.selected_plugins || []).slice();
      var idx = cur.indexOf(plg);
      if (idx >= 0) cur.splice(idx, 1); else cur.push(plg);
      commitPlugins(cur); return;
    }
    if (act === 'quickdeploy'){ doQuickDeploy(); return; }
    if (act === 'copygw'){
      try{ var pr = copyText(GATEWAY_CMD); if (pr && pr.catch) pr.catch(function(){}); }catch(e){}
      Q.msg = '已复制：' + GATEWAY_CMD + '（在桌面终端执行后回到本面板点「重新读取状态」）'; Q.msgCls = 'ok'; renderDom(true); return;
    }
    if (act === 'copydl'){
      var t2 = tierOf(Q.plan, tid) || (Q.plan && tierOf(Q.plan, Q.plan.current)) || {};
      var hint = (t2.download && t2.download.hint) || '';
      if (hint){ try{ var p2 = copyText(hint); if (p2 && p2.catch) p2.catch(function(){}); }catch(e2){} Q.msg = '已复制下载命令（curl -C - 可断点续传；放好权重后点「一键启动该模型」）'; Q.msgCls = 'ok'; }
      else { Q.msg = '该档没有下载引导命令（外部网关模型请复制网关启动命令）'; Q.msgCls = 'warn'; }
      renderDom(true); return;
    }
    if (act === 'deploy'){ startModel(pid, 'deploy', 'deploy'); return; }
    if (act === 'ensure'){ startModel(pid, 'ensure', 'ensure'); return; }
    if (act === 'test'){ startModel(pid, 'test', 'test'); return; }
  }
  function copyText(txt){
    try{ if (navigator.clipboard && navigator.clipboard.writeText){ return navigator.clipboard.writeText(txt); } }catch(e){}
    try{
      var ta = document.createElement('textarea'); ta.value = txt; ta.style.position = 'fixed'; ta.style.left = '-9999px';
      document.body.appendChild(ta); ta.select(); try{ document.execCommand('copy'); }catch(e2){}
      document.body.removeChild(ta);
    }catch(e3){}
    return null;
  }

  /* ---------------- 事件（只处理本条目内控件） ---------------- */
  function onInput(e){
    try{
      var t = e.target; if (!t || !t.closest) return;
      if (!t.closest('[data-w56t-range]')) return;
      var host = t.closest('#bmS2Root [data-aiab-item="' + ITEM_U + '"]'); if (!host) return;
      if (!Q.plan) return;
      var c = clampNo(Q.plan, t.value);
      Q.dragging = true;
      if (c.clamped){
        var wt = tierAtNo(Q.plan, c.was) || {};
        Q.preview = c.no; Q.previewLocked = 0;
        Q.msg = '第 ' + (wt.tier || c.was) + ' 档（' + (wt.name || '') + '）超出你的配置上限：' + (wt.lock_reason || c.reason) + ' → 已停在最高可达 ' + ((tierAtNo(Q.plan, c.no) || {}).tier || '') + '（' + ((tierAtNo(Q.plan, c.no) || {}).name || '') + '）';
        Q.msgCls = 'warn';
        try{ t.value = String(c.no); }catch(e2){}
      } else {
        Q.preview = c.no; Q.previewLocked = 0; Q.msg = ''; Q.msgCls = '';
      }
      updateDetailDom();
    }catch(ex){ err('input:' + (ex && ex.message || ex)); }
  }
  function onChange(e){
    try{
      var t = e.target; if (!t || !t.closest) return;
      if (!t.closest('[data-w56t-range]')) return;
      var host = t.closest('#bmS2Root [data-aiab-item="' + ITEM_U + '"]'); if (!host) return;
      if (!Q.plan) return;
      Q.dragging = false;
      var res = handleRange(Q.plan, t.value);
      Q.preview = res.no; Q.previewLocked = 0;
      Q.msg = res.msg || ''; Q.msgCls = res.msgCls || '';
      if (res.clamped){ try{ t.value = String(res.no); }catch(e2){} renderDom(true); return; }
      if (!res.save){ renderDom(true); return; }
      commitTier(res.tier.tier, res.tier.no);
    }catch(ex){ err('change:' + (ex && ex.message || ex)); }
  }
  function onClick(e){
    try{
      var t = e.target; if (!t || !t.closest) return;
      var host = t.closest('#bmS2Root [data-aiab-item="' + ITEM_U + '"]'); if (!host) return;
      var b = t.closest('[data-w56t-act]');
      if (b){
        e.preventDefault();
        if (b.getAttribute('data-w56t-act') === 'advanced'){
          var adv = host.querySelector('[data-w56t-adv]');
          if (adv){ adv.open = !adv.open; Q.advanced = !!adv.open; }
          return;
        }
        doAct(b.getAttribute('data-w56t-act'), b); return;
      }
      var s = t.closest('[data-w56t-seg]');
      if (s && Q.plan){
        e.preventDefault();
        var no = parseInt(s.getAttribute('data-w56t-seg'), 10);
        var pk = pickSeg(Q.plan, no);
        Q.preview = pk.viewNo; Q.previewLocked = pk.viewLocked ? 1 : 0;
        Q.msg = pk.msg || ''; Q.msgCls = pk.msgCls || '';
        if (pk.save && pk.tier){ commitTier(pk.tier.tier, pk.tier.no); return; }
        renderDom(true);
      }
    }catch(ex){ err('click:' + (ex && ex.message || ex)); }
  }

  function tick(){
    try{
      var api = window.__bmS2; if (!api || !api.state) return;
      var st = api.state(); if (!st.open || st.group !== 'ai') return;
      var el = ensureItem(); if (!el) return;
      if (!Q.plan && !Q.busyFetch) refresh(true);
      else if (!Q.busyFetch && (Date.now() - Q.at) > 4500) refresh(true);
      else renderDom();
    }catch(e){ err('tick:' + (e && e.message || e)); }
  }

  injectGroup();
  if (typeof document !== 'undefined' && document.addEventListener){
    document.addEventListener('click', onClick, false);
    document.addEventListener('input', onInput, false);
    document.addEventListener('change', onChange, false);
  }
  if (typeof setInterval === 'function'){ try{ setInterval(tick, 1000); setTimeout(tick, 500); }catch(e){} }

  window.__bmAiTierW56 = {
    ver: VER, item: ITEM_U, sectionId: SEC_ID, lsKey: LS_KEY, gatewayCmd: GATEWAY_CMD,
    html: function(plan, ui){ return html(plan, ui); },
    htmlSegs: function(plan, pv){ return htmlSegs(plan, pv); },
    htmlDetail: function(plan, no, ui){ var t = tierAtNo(plan, no); return htmlDetail(plan, t, ui || {}); },
    htmlAdvanced: function(plan, ui){ return htmlAdvanced(plan, ui || {}); },
    api: {
      META: META, PLUGINS: PLUGINS, LEGACY8: LEGACY8,
      normHw: normHw, reachOf: reachOf, lockReasonOf: lockReasonOf, resolveVariant: resolveVariant, buildPlanFromContract: buildPlanFromContract,
      tiersOf: tiersOf, tierAtNo: tierAtNo, tierOf: tierOf, maxIdx: maxIdx, curIdx: curIdx,
      clampNo: clampNo, handleRange: handleRange, pickSeg: pickSeg, savePatch: savePatch, variantPatch: variantPatch, pluginPatch: pluginPatch,
      bnLabel: bnLabel, statusCls: statusCls, budgetOf: budgetOf
    },
    state: function(){
      return { ver: VER, src: Q.src, hasPlan: !!(Q.plan && Q.plan.ok !== false), current: Q.plan ? Q.plan.current : '',
               currentNo: Q.plan ? Q.plan.current_no : 0, maxNo: Q.plan ? maxIdx(Q.plan) : 0,
               preview: Q.preview, previewLocked: Q.previewLocked, msg: Q.msg, msgCls: Q.msgCls, busy: Q.busy,
               advanced: Q.advanced, route: Q.route, err: Q.err, hasItem: !!(byId('bmS2Root') && $('.bmS2-item[data-bm-s2-uid="' + ITEM_U + '"]')), errors: errs.slice(-10) };
    },
    refresh: function(force){ Q.at = 0; return refresh(!!force); },
    applyRes: function(res){ applyRes(res || [], true); },
    preview: function(no){ if (!Q.plan) return; var c = clampNo(Q.plan, no); Q.preview = c.no; Q.previewLocked = 0; renderDom(true); },
    commit: function(no){ if (!Q.plan) return; var c = clampNo(Q.plan, no); if (c.clamped) return; var t = tierAtNo(Q.plan, c.no); if (t && !t.locked) commitTier(t.tier, t.no); },
    commitAuto: function(){ if (Q.plan) commitTier('auto', Q.plan.recommended_no); },
    commitModel: commitModel, commitPlugins: commitPlugins,
    act: doAct,
    tick: tick,
    _setPlan: function(p, st, src){ Q.plan = p || null; Q.raw = st ? { ab: st } : null; Q.src = src || 'mock'; Q.at = Date.now(); Q.preview = p ? curIdx(p) : 0; Q.route = null; renderDom(true); },
    _reset: function(){ Q.plan = null; Q.raw = null; Q.src = ''; Q.at = 0; Q.busy = false; Q.busyFetch = false; Q.preview = 0; Q.previewLocked = 0; Q.msg = ''; Q.msgCls = ''; Q.dragging = false; Q.advanced = false; Q.act = {}; Q.ensured = {}; Q.err = ''; Q.lastLs = ''; Q.route = null; }
  };
})();
