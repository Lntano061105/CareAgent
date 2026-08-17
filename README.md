# SmartCare Agent

面向居家康养场景的记忆增强、证据约束和运行时能力成长智能体原型。

本文档既是项目使用说明，也是后续开发者或其他智能体的接手手册。接手前请先阅读“当前状态”“不可破坏的约束”和“接手清单”。

> 本系统只用于科研与健康管理辅助，不构成诊断、处方或治疗建议。仓库中的姓名、健康指标、用药和家庭事件均为虚构测试数据。

## 1. 当前状态

截至 2026-08-17，项目已经完成：

- 单一 `CareAgent` 运行循环；
- SQLite 结构化健康记忆和会话记忆；
- 血压、血糖、体重、心率、体温的自然语言录入、校验、单位归一化和趋势查询；
- 健康档案、用药、体检文本、生活方式和提醒工具；
- 模型驱动的天气技能成长：首次天气需求由普通模型识别能力缺口，独立技能模型组合已注册 Open-Meteo 工具生成声明式工作流，验证并热加载后继续本轮查询；缺少地点时由技能自然追问，并只保存“原始问题、智能体追问、待补输入”三项短期任务上下文，用于接住下一轮地点补充，结果再由普通模型在证据约束下表达；
- 位于模型及工具之前的固定急症安全短路；
- 工具事实稿、大模型口语化、证据校验和本地回退；
- 主动关怀与冷却防打扰；
- Episode 评分、工具顺序提炼、回放门控和版本化策略；
- 受控能力任务、即时受理反馈、后台构建、运行时热加载和成功/失败通知；
- 主动语音提醒、任意命名清单和日常计数器；
- 未知任务分析、工具检索、能力规划与受限声明式工作流单次联合生成、规划—工作流一致性校验、隔离试运行、虚构用户多轮任务模拟、权限扫描、热加载和反馈版本升级；
- 普通会话模型与技能编程模型的独立配置，以及普通模型对已安装声明式技能的受限语义选择；
- 测试台两阶段交互：提交后立即受理回应，后台技能创建完成或失败后再追加最终结果；
- 通知输出解耦：调度器只发布统一通知，测试页面始终可作为文本输出通道；真实语音适配器可并行订阅，同一通知分别记录页面展示与语音播报状态；
- 首次提醒由普通会话模型理解事项与时间，再由独立技能模型在一次响应中联合生成不可执行的 `CapabilityPlan` 与可复用声明式工作流；平台独立核对规划中的工具、最小权限、必需输入、安全规则、测试旅程及其与工作流的一致性，随后才进入沙箱、虚构用户多轮模拟、权限扫描和确定性调度；
- 注册工具类技能采用工具契约快速路径：确定性验证全部通过后立即热加载，体验复核延后到真实用户反馈或后续版本；验证失败仍依据本地真实错误修订并完整重验。纯状态技能继续保留最多三轮的模型体验共创闭环；
- 提醒事项由普通模型做语义理解，到期话术在调度前由普通模型生成温暖表达并执行事实锚点保护，失败时使用自然本地回退；
- BM1684 无浏览器板卡语音链：讯飞 MSC 在板卡本地持续检测“小康”，命中后才进行 ALSA 请求录音；请求录音优先由 WebRTC VAD 判断人声并以自适应底噪检测兜底，再进入百度 ASR、同一 `CareAgent`、百度 TTS 与 ALSA 播放；测试页面只负责远程观察会话和设备状态；
- ASR 转写质量过滤：纯语气词、重复拟声和常见幻觉文本在进入 Agent 前丢弃，短急症词和正常短请求继续放行，页面只显示累计拦截次数；
- 算能 SG200X/TPU-MLIR 唤醒词适配边界。

当前自动化基线为 **121/121 通过**，其中板卡语音、讯飞适配与 VAD 专项为 **25/25 通过**。测试覆盖页面文本通知、用户隔离、即时受理、异步最终结果、物理语音不等待长时声明式技能合成、技能构建期间继续普通陪伴对话、重复技能需求合并、后台完成通知避让当前语音轮次、急症短路、敏感字段脱敏、非技术化页面、板卡固定录放命令、固定 ASR/TTS 服务边界、讯飞本地 PCM 唤醒输入、唤醒阶段不调用百度 ASR、播放时暂停唤醒录音、WebRTC VAD 选择与自适应底噪降级、预录缓冲、唤醒后静音不调用 ASR/Agent、固定提示音频缓存、安全筛查后受理话术与Agent并行、前端语音四态、ASR 降级门控、杂音转写过滤、短急症词保留、语音急症不播普通受理话术、完整运行数据空白启动、板卡测试服务重启前技能专用清理且保留会话与健康记忆、容器继承板卡本地时区，以及提醒和天气能力的独立模型技能合成、能力规划—工作流一致性校验、同轮或首次任务延迟执行、虚构用户多轮任务模拟、确定性错误优先的候选修订、技能热加载与复用、动态参数防写死、天气任务精简上下文续接及跨用户隔离、陪伴式表达、血压偏高行动建议、药物越权润色回退、外部服务失败和独立权限门控。2026-08-16 的页面失败证据表明，旧提醒技能会被“动作、槽位或歧义边界”审查阻断；该提醒语义契约模块现已删除。普通模型只返回事项与可调度时间，多余旧字段被忽略，确定性代码只检查时间是否合法并负责调度。

2026-08-17 起，首次提醒不再把内置模板的快速激活展示成“从零进化”。普通模型先提取事项和时间，独立技能模型再生成调用 `set_health_reminder` 的声明式工作流；候选依次经过结构校验、隔离试运行、虚构用户缺参/补参模拟和权限扫描。对于已注册工具支撑的技能，上述确定性验证全部通过后立即热加载，体验复核不再阻塞首次使用；失败候选直接依据真实验证错误修订。页面和板卡语音先给出简短受理答复，后台成功或失败通过通知流追加。用户消息按请求收到时间立即持久化，不再因等待模型而显示在技能通知之后。

同日 BM1684 最小真实模型复测从 0 个技能开始，以虚构请求“晚上7点钟提醒我下楼散步”验证工具契约快速路径。普通模型调用 3 次，独立技能模型只调用 1 次；总耗时 96.213 秒，能力构建 94.851 秒，相比优化前分别缩短 61.72% 和 62.07%。沙箱、虚构用户多轮模拟、权限扫描和工具权限均未跳过；标题为“下楼散步”，一次性调度为 `2026-08-17T19:00:00+08:00`。这是单一样本科研原型结果，不代表稳定性能上界。详见 [注册工具技能快速路径与真实时延复测](test_artifacts/scheduled_task_skill/REGISTERED_TOOL_FAST_PATH_20260817.md)。

随后在 BM1684 上顺序执行 10 次相同虚构请求，每轮均使用独立临时数据库并从 0 个动态技能开始。最终创建、热加载和调度成功率为 **10/10**，标题与 19:00 一次性调度全部正确；首次候选直接通过率为 **8/10**，另外两轮分别在第 2、3 个候选修复后成功。总耗时均值 121.581 秒、中位数 103.885 秒、P90 120.341 秒，范围 54.937–380.597 秒。失败候选分别暴露了不受支持的嵌套回复占位符和未被工具调用支撑的多余权限，均被本地验证拒绝且未执行。该结果说明最终创建链在本批次 10/10 成功，但首次候选质量和模型长尾时延仍不稳定。详见 [独立技能创建 10 次真实稳定性测试](test_artifacts/scheduled_task_skill/SKILL_CREATION_STABILITY_10_RUNS_AUDITED_20260817_034147.md)。

在上述 10 轮旧流程基线之后，技能创建进一步改为 `CapabilityPlan + Workflow` 单次联合生成。2026-08-17 10:23 的 BM1684 最终真实复测仍从 0 个技能开始：普通模型 `qwen3.7-flash` 调用 3 次且思考关闭；独立技能模型 `deepseek-v4-flash` 调用 1 次、思考开启且未回退。技能模型联合生成耗时 102.906 秒，能力构建 103.461 秒，端到端总耗时 111.903 秒；首候选通过规划一致性、沙箱、虚构用户多轮模拟和权限扫描，标题为“下楼散步”，一次性调度为 `2026-08-17T19:00:00+08:00`。该次结果本身只是 1 个真实成功样本；后续 20 轮重复实验见下一段。详见 [CapabilityPlan 与 Workflow 单次联合生成实现及真实验证](test_artifacts/scheduled_task_skill/CAPABILITY_PLAN_JOINT_GENERATION_20260817.md)。

随后对联合规划版本顺序执行 20 轮真实模型重复实验，每轮使用独立临时数据库并从 0 个动态技能开始。最终创建、热加载和 19:00 调度为 **20/20**，首候选直接通过为 **15/20**；规划一致性和规划契约均为 **20/20**。普通模型共请求 60 次且思考关闭；独立技能模型共请求 28 次且思考开启，其中形成 25 个候选、5 次候选修订、3 次请求未形成候选。总耗时均值 102.575 秒、中位数 94.337 秒、P90 151.697 秒，范围 43.362–236.230 秒。五个首候选分别因测试旅程取值无效、固定安全规则不完整或缺参时没有自然追问路径被平台拒绝，均未执行；修订候选完整重验后才激活。该批次只使用同一个标准请求，不能外推为开放任务成功率或生产可靠性。详见 [联合规划版技能创建 20 次真实稳定性测试](test_artifacts/scheduled_task_skill/SKILL_CREATION_STABILITY_20_RUNS_AUDITED_20260817_111753.md)。

同日进一步顺序执行 3 轮真实“五分钟后提醒我下楼散步”到期测试，每轮仍从 0 个动态技能和独立临时数据库开始，并等待调度事件实际触发。三轮计划时间均精确等于用户请求时间加 300 秒，而不是技能完成时间加 300 秒；技能分别在请求后 123.752、65.736、135.299 秒完成，实际通知分别在请求后 300.189、300.249、300.189 秒出现，即晚 0.189、0.249、0.189 秒。提醒文本均为“提醒您，现在该下楼散步了。慢慢来，不着急。”。该测试证明文本通知和记录型语音适配器收到事件，不证明物理扬声器可闻。详见 [五分钟相对提醒 3 轮真实到期测试](test_artifacts/scheduled_task_skill/RELATIVE_REMINDER_5MIN_3_RUNS_20260817_114843.md)。

同日又在本地隔离数据库中使用虚构“张阿姨”顺序执行 27 轮、8 类专家演示对话，真实调用普通模型与独立技能模型，不采集麦克风或播放物理扬声器。离线语义与工具证据复核后为 **20/27 轮通过**；4/4 个能力任务完成并热加载，其中提醒工作流构建 50.198 秒、天气工作流构建 83.793 秒。血压记录、血压行动建议、趋势、明确用药不确定提示、胸痛急症、轻微跌倒、提醒调度与复用、清单和喝水计数通过。失败暴露了自然说法“吃一片氨氯地平”未进入用药工具、“刚摔倒，现在越来越困”未走固定急症短路、天气技能创建后没有接住“我在深圳”、无工具证据却声称已记录，以及提醒拨号歧义。普通模型调用 30 次且思考关闭；独立技能模型调用 3 次且思考开启，其中 2 次收到候选、1 次未形成候选。完整对话、工具证据、技能阶段和延迟见 [模拟老人27轮专家演示审计报告](test_artifacts/dialogues/expert_simulated_dialogues_audited_20260817_121549.md)。这些历史失败必须保留，不能用 121 项桩模型单元测试通过来覆盖真实口语差异；其中天气续接问题已在后续精简任务上下文改造中单独处理。

2026-08-16 的历史普通模型复测先发现模型把一次性“晚上7点”误扩成“每天晚上7点”；该轮按人工审计判为失败，随后增加“不得新增重复频次”的事实一致性保护和真实脚本断言。最终复测正确得到事项“下楼散步”、一次性“晚上7点”、当日 19:00 调度，独立技能模型调用为 0，总时延 2.100 秒。该结果只代表改造前的提醒种子路径，完整审计见 [提醒语义契约移除与真实模型复测](test_artifacts/scheduled_task_skill/REMINDER_CONTRACT_REMOVAL_AUDIT_20260816.md)。

2026-08-16 的天气报告记录的是改造前的固定规划器基线：第一轮缺少城市时追问，第二轮调用固定天气工具，独立技能模型调用 0 次。该结果仅保留作历史对照，不能再代表当前实现。2026-08-17 起，固定天气意图和地点正则已从规划器移除；首次天气需求必须经过普通模型能力缺口判断、独立技能模型合成、沙箱、虚构用户多轮任务模拟与权限验证、热加载，再由动态技能调用固定端点工具。技能缺少地点并追问后，系统只持久化同一用户、同一会话内的原始请求、刚才追问和待补输入，10 分钟后过期，任务完成即删除；健康档案、长期偏好和其他会话内容不会作为该技能续接上下文发送给模型。构建测试会模拟“缺少地点→自然追问→用户补充深圳→调用天气工具”；只会重复追问但从不调用工具的候选会失败并进入下一轮修订。服务启动时还会复查旧声明式技能并停用不再满足该任务闭环的版本。两次早期真实模型复测均成功完成“追问城市→我在深圳→调用 Open-Meteo→清除待完成上下文”，但最终回答遗漏原始“是否带伞”问题；后续已把带伞判断纳入确定性事实稿。其后的 10 轮真实复测均使用隔离临时数据库和虚构地点：8/10 轮完成天气工作流创建与热加载，7/10 轮完成完整两轮闭环，8/10 轮取得 Open-Meteo 工具证据并清除待完成上下文；两个失败轮为独立技能模型没有返回候选，未执行外部工具；另一个失败轮虽创建并查询成功，但首轮未明确追问地点，被按对话体验标准判为失败。普通模型为 `qwen3.7-flash` 且思考关闭，独立技能模型为 `deepseek-v4-flash` 且思考开启、没有回退为普通模型。详见 [天气技能精简上下文 10 次真实稳定性测试](test_artifacts/weather/WEATHER_SKILL_CREATION_STABILITY_10_RUNS_20260817_155946.md)、[第一次精简上下文真实测试](test_artifacts/weather/weather_context_followup_20260817_143951.md)、[第二次精简上下文真实测试](test_artifacts/weather/weather_context_followup_20260817_144327.md) 和 [天气能力动态技能化改造报告](test_artifacts/weather/DYNAMIC_WEATHER_SKILL_REDESIGN_20260817.md)；历史对照见 [天气能力与多轮真实模型验证](test_artifacts/weather/WEATHER_CAPABILITY_20260816.md)。

同日血压偏高建议链路在 BM1684 使用虚构数据完成真实验证：系统将历史查询、趋势计算和受控生活建议组合为同一回答，普通模型调用 1 次并通过事实与安全一致性保护，独立技能模型调用 0 次，最终轮时延 1.358 秒。完整证据见 [血压偏高建议链路与真实模型验证](test_artifacts/blood_pressure_guidance/BLOOD_PRESSURE_GUIDANCE_20260816.md)。

### 1.1 仍需人工完成的配置

BM1684 测试环境中，普通模型与独立技能模型的三项配置均非空。普通模型为 `qwen3.7-flash`，技能模型为 `deepseek-v4-flash`。当前首次提醒与其他未知任务一样调用独立技能模型生成受限声明式工作流；普通模型只负责提醒语义理解和已安装技能命中。Schema、权限、DSL、沙箱和健康写入校验仍不可绕过。

同日 BM1684 已识别 Jieli USB 复合声卡的录音和播放端点，`linaro` 已加入 `audio` 组；1 秒 16kHz/单声道/16位录音读取到预期 32,000 字节，本地测试音成功提交给 `aplay`。SmartCare 自己的 `.env` 中百度语音凭证与录放设备配置均已确认存在且非空，但真实“唤醒—请求—回答—播放”仍需现场说话和听音确认，不能仅凭配置状态推断成功。审计见 [BM1684板卡语音接入报告](test_artifacts/board_voice/BOARD_VOICE_BRINGUP_20260816.md)。

随后进行的最小真实唤醒冒烟中，“小康”被正确命中，录音、两次转写、普通会话处理、TTS 与播放器调用均完成，独立技能模型调用为 0；但后续请求被 ASR 识别为“杨小刚。”，语义质量判为失败。该结果只证明端到端通路已接通，不证明当前麦克风参数或 ASR 准确率已经满足现场使用；扬声器是否真实可闻仍需现场人员确认。

同日进一步把正式唤醒后端改为 SmartCare 独立适配的讯飞 MSC 本地声学唤醒。旧 SDK 为 AArch64 但要求 glibc 2.34，BM1684 宿主系统为 glibc 2.31，因此没有升级系统库，而是使用 Ubuntu 22.04 隔离运行镜像，只映射 SmartCare 目录、host network 和 `/dev/snd`。真实板卡探测已完成动态库加载、MSC 登录、唤醒资源加载及会话创建，页面状态为 `iflytek_msc_local`、无降级原因，容器内 `arecord` 正在监听；真实声学命中和扬声器可闻性仍需现场说“小康”并听音确认。审计见 [讯飞本地唤醒适配报告](test_artifacts/board_voice/IFLYTEK_WAKE_ADAPTATION_20260816.md)。

不要在 README、测试报告、日志或提交记录中写入真实密钥。

## 2. 项目定位与来源边界

本项目不是 HealthClaw 与 Smartrobotv3 的协议连接层，而是重新开发的单智能体系统：

- HealthClaw 仅用于分析结构化健康数据、趋势分析和健康工具需求；
- Smartrobotv3 仅用于分析本地智能体交互、语音简短表达和记忆测试需求；
- 本仓库的任务循环、数据表、工具、能力成长流水线和安全门控均为新实现。

当前明确不包含：完整隐私与身份权限模型、高风险操作统一确认、设备自动接入、穿戴设备分析、医学影像、组学分析以及完全离线 ASR/TTS。

## 3. 总体架构

```mermaid
flowchart TD
    MIC["BM1684麦克风"] --> K["讯飞MSC本地声学唤醒：等待“小康”"]
    K --> REC["命中后进行ALSA请求录音"]
    REC --> VAD["WebRTC人声检测；自适应底噪兜底"]
    VAD --> ASR["固定在线ASR适配器"]
    ASR --> U["用户文本或唤醒后的请求转写"]
    U --> S["固定危险症状筛查"]
    S -->|"命中急症"| E["固定急救提示，不调用模型和普通工具"]
    S -->|"常规请求"| C["意图识别与任务规划"]
    C -->|"提醒"| CR["普通模型理解事项和时间，确定性校验后调度"]
    C -->|"未命中"| M["结构化记忆检索"]
    M --> I["意图识别与受限规划"]
    I --> T["注册工具执行"]
    T --> D["确定性事实稿"]
    D --> L["普通模型口语化"]
    L --> G["事实与安全校验"]
    G --> R["回复、轨迹和Episode入库"]
    R --> TTS["固定在线TTS适配器"]
    TTS --> SPK["BM1684扬声器"]
    R --> X["受约束策略演化"]

    R -->|"发现未知执行需求"| B["建立后台能力任务，并先向用户确认已受理"]
    B --> A["分析需求并检索工具目录"]
    A --> W["技能模型一次生成不可执行规划与声明式工作流"]
    W --> PV["平台核对工具、最小权限、输入和测试旅程"]
    PV --> Q["内存隔离试运行"]
    Q --> P["权限和危险字段扫描"]
    P --> J["技能模型参与陪伴体验共创"]
    J -->|"有实质问题且未超限"| W
    J -->|"足够好用或只剩体验建议"| H["版本化持久化与热加载"]
    P -->|"失败"| F["失败关闭并保留审计"]
    H --> N["统一持久通知"]
    N --> T["页面文本消息与独立送达确认"]
    N --> V["可选 VoiceOutput 语音播报"]
    F --> VF["失败原因返回用户并写入统一通知"]
```

### 3.1 主请求链

`CareAgent.run()` 的固定顺序是：

1. 建立或恢复会话；
2. 固定急症筛查；
3. 普通模型优先匹配已安装声明式技能；对带有已注册外部工具检索线索但尚无技能的请求，执行能力缺口判断；
4. 若需新能力，独立技能模型合成并验证工作流，热加载后继续处理本轮请求；
5. 其余请求加载结构化记忆并进入规则意图分类与规划；
6. 提醒请求由普通模型直接理解事项和时间；模型不可用时进入规则兜底，调度前始终执行确定性时间校验；
7. 注册工具执行；
8. 提醒类能力补全；
9. 证据约束回答生成；
10. 会话、运行轨迹和 Episode 入库；
11. 受约束策略观察。

急症筛查必须始终位于模型、动态技能和普通工具之前。

### 3.2 回答生成链

工具回答不是直接拼接数据库字段，也不是完全交给大模型：

```text
结构化工具证据
→ 确定性事实稿
→ 普通文本模型口语化
→ 数字、单位、药名、提醒内容和安全边界校验
→ 通过则返回自然表达，失败则返回本地事实稿
```

异常数据拒绝、用药不确定、相互作用资料缺失和急症提示等受保护回答不经过自由润色。

## 4. 运行时能力成长

### 4.1 种子能力

| 模板 | 示例 | 作用 |
|---|---|---|
| `conversation_checklist` | `创建一个采购清单` | 创建任意名称的个人清单 |
| `daily_counter` | `以后帮我统计喝水次数` | 创建任意名称的日常计数器 |
| `declarative_workflow` | `2分钟后提醒我喝水`、`增加家庭物品位置记忆` | 由技能模型为提醒或其他未知任务生成受限声明式技能 |

清单和计数器仍保留为高频离线种子模板；新建提醒不再使用 `scheduled_voice_notification` 快捷模板。旧数据库中的该模板仅为兼容历史版本保留，完全空白启动后的首次提醒必须进入 `declarative_workflow` 合成管线。种子模板也不是两个固定业务功能：清单可生成采购、复诊资料或出门检查清单；计数器可生成喝水、散步或翻身计数。

### 4.2 未知技能构建流水线

未知功能请求执行以下后台阶段，每个阶段写入 `capability_build_events`；由普通模型发现已注册外部工具缺口时，还会先记录 `capability_gap_analysis`：

1. `analyze_requirement`：保存并分析原始需求；
2. `search_tools`：读取 `ToolRegistry.catalog()`；
3. `synthesize_workflow`：由专用技能模型生成 JSON 候选；
4. `sandbox_test`：只使用内存状态逐路由干运行，不调用真实工具；
5. `dialogue_simulation`：使用虚构槽位模拟缺参和补参后的连续对话；确认缺参时会追问，信息完整时会调用原任务所需注册工具；工具仅使用隔离桩，不访问真实外部服务；
6. `permission_security_scan`：校验权限、操作、工具名、大小和危险字段；
7. `model_quality_review`：兼容保留的审计阶段名；技能模型实际只接收用户需求、自然示例和用户可见试用摘要，以“陪伴技能体验共创伙伴”身份提出好用性与表达建议；
8. `candidate_revision`：存在实质可用性问题时生成具体改进意见，最多三轮；每轮都重新执行结构、权限、沙箱、多轮任务模拟和安全扫描；纯文案偏好只记录为建议；
9. `hot_load`：硬验证全部通过，且技能已足够好用或只剩体验建议时，写入版本化能力并更新当前进程注册表；未经完整验证的新候选不会激活。

直接 Python 文本调用可以等待任务进入成功或失败终态；测试页面和物理语音遇到可能持续较久的声明式技能合成时先返回受理答复，后台任务继续到明确终态。两种方式的成功和失败都会写入统一 `notifications` 事件流；测试页面始终可以把事件显示为文本消息，部署端注入 `VoiceOutput` 后还可并行语音播报。`notification_deliveries` 分别保存 `text` 与 `voice` 的排队、送达或失败状态，不能再用一个总状态推断机器人已经发声。

已安装的声明式工作流由普通会话模型在当前已激活能力中选择；工具调用需要的动态参数也由普通模型从本轮原话提取，但只能填入工作流已声明的占位符。提醒技能的事项、规范化时间和审计原话由专用 `ReminderInterpreter` 提供，随后执行技能模型已生成并通过验证的 `set_health_reminder` 路由；确定性时间服务仍在写入前和调度前复核。模型选择器断连或返回无效 JSON 时，只有明确允许的规则兜底或不依赖动态参数的旧工作流可以继续，两条路径都不能扩大工具权限或绕过 DSL 运行时。

### 4.3 声明式 DSL

当前允许的操作：

- `state.put`
- `state.get`
- `state.increment`
- `state.append`
- `state.list`
- `tool.call`，仅允许调用 `ToolRegistry` 已注册工具
- `respond`

当前权限：

- `state:read`
- `state:write`
- `health:read`
- `health:write`
- `external:weather`

指标、档案、用药、体检、生活方式和提醒写入工具必须声明 `health:write`。只声明 `health:read` 的工作流不能调用写入工具。天气属于外部网络读取，调用 `get_current_weather` 必须单独声明 `external:weather`；健康读取权限不会隐式授予外部访问权。注册工具可以声明运行时输入字段；天气技能必须把地点写成 `$location`，由普通模型在每次调用时从本轮原话提取。把“深圳”等一次测试值固化进技能会在扫描阶段被拒绝。

以下内容会被拒绝：`code`、`python`、`import`、`shell`、`command`、URL、密钥、文件路径、未知工具、未知操作、超长工作流和未声明权限。

这里的“沙箱”是声明式解释器的内存干运行，不是允许执行任意代码的操作系统容器。不要把 `exec`、`eval`、动态 import 或模型生成脚本加入当前生产链。

### 4.4 反馈与版本迭代

每次动态能力使用写入 `capability_usage`。当用户在使用某个声明式技能后说：

```text
这个功能需要改
这个功能不好用
这个功能有问题
```

系统会把最近能力、当前工作流和用户反馈重新送入完整构建流水线。新版本必须重新经过合成、沙箱、安全扫描和模型质量审查；审查发现问题时只生成下一轮候选，不能直接修改活动技能。成功后以同名更高版本热切换，原状态继续保留。

### 4.5 Hermes 启发的技能进化 v3

[SmartCare Constrained Skill Evolution v3](docs/HERMES_INSPIRED_SKILL_EVOLUTION_V3.md) 给出了下一阶段设计。它借鉴 Hermes Agent 的渐进式技能加载、技能包、Curator、快照回滚和 Cron preflight，但继续坚持 SmartCare 的白名单 DSL、ToolRegistry、健康权限和失败关闭。

v3 计划增加：

- Level 0 技能摘要索引、Level 1 完整契约和 Level 2 按需参考资料；
- `seed / user_directed / model_generated / admin_installed` 来源；
- `frozen / user_managed / curator_managed / admin_managed` 维护策略；
- 不可变技能版本、snapshot、rollback、pin、archive 和 restore；
- 前台用户驱动修订与后台 Curator 整理双闭环；
- 技能 Bundle、依赖差异检测和定时任务执行前预检；
- 语义命中率、错误晋级率、版本收益、回退率和 P50/P95 时延评价。

这些内容目前是目标架构，不是现有完成项。当前同名技能激活会覆盖 `dynamic_capabilities` 中的旧配置；完整版本历史、Curator、Bundle 和依赖预检尚未实现。第一阶段应先补治理元数据和不可变版本，不改变现有 DSL、安全扫描和执行权限。

## 5. 项目目录

```text
SmartCareRobot_Suanneng/
├─ src/smartcare_agent/       核心实现
├─ src/smartcare_agent/edge/  SG200X唤醒词适配边界
├─ tests/                     单元测试与授权后执行的真实模型测试
├─ docs/                      架构、能力成长和论文对比问题集
├─ deploy/sg200x/             TPU-MLIR部署说明与示例清单
├─ test_artifacts/            已保存的真实对话、失败分析和最终报告
├─ data/                      默认SQLite数据库目录，运行时生成
├─ .env                      本地密钥与模型配置，不应提交
├─ .env.example              安全配置模板
└─ pyproject.toml             包信息与命令行入口
```

### 5.1 核心模块职责

| 文件 | 职责 |
|---|---|
| `agent.py` | 总任务循环、模型选择、动态能力接入、运行收尾 |
| `models.py` | 请求、结果、意图、风险、工具调用等数据类型 |
| `planner.py` | 规则意图分类和受限工具规划 |
| `tools.py` | 工具注册表及健康工具实现 |
| `weather.py` | 固定 Open-Meteo 地理编码和天气适配器；模型与动态工作流不能替换端点 |
| `metrics.py` | 指标抽取、单位归一化、合理范围校验和摘要 |
| `storage.py` | SQLite schema 及全部持久化接口 |
| `memory.py` | 结构化上下文构建、对话写入和长期偏好清洗 |
| `safety.py` | 固定急症信号短路 |
| `responder.py` | 事实稿、口语化、事实漂移校验和本地回退 |
| `model_gateway.py` | OpenAI兼容 Chat Completions 网关、重试、JSON和思考模式 |
| `care.py` | 主动关怀和冷却机制 |
| `evolution.py` | Episode 评分、工具顺序提炼、回放和策略晋级 |
| `capabilities.py` | 后台能力任务、模板、调度器、热加载、语音通知和反馈升级 |
| `skill_runtime.py` | 未知技能合成、DSL扫描、内存沙箱和运行时解释器 |
| `speech.py` | ASR/TTS/VoiceOutput 协议及合成播放适配器 |
| `board_audio.py` | BM1684 无浏览器录音、VAD端点截断、ALSA/PulseAudio 播放和设备探测 |
| `voice_activity.py` | WebRTC人声检测、自适应底噪降级与实际后端状态 |
| `speech_baidu.py` | 固定百度 OAuth、ASR 与 TTS 适配器；端点不可由模型修改 |
| `iflytek_wake.py` | 讯飞 MSC ABI、本地唤醒会话、固定 arecord PCM 输入、暂停/恢复和真实错误状态 |
| `wake_word.py` | 唤醒词前缀匹配、重复词清理和同句请求提取；不规划任务、不调用 Agent |
| `voice_runtime.py` | 等待唤醒、语音四态、急症优先、受理与任务并行、固定提示缓存、分段时延和同一 CareAgent 接入 |
| `voice_filter.py` | 在 Agent 之前过滤纯语气词、重复拟声和常见 ASR 幻觉，同时保护短急症请求 |
| `notifications.py` | 统一通知事件与可替换输出通道；文本交付持久化，语音按部署适配器可选启用 |
| `edge/kws.py` | 唤醒词后端接口、去抖和算能后端边界 |
| `cli.py` | 交互、单次请求、JSON输出和主动关怀命令行入口 |
| `dashboard.py` | 异步测试请求、实时状态 API、脱敏和测试台服务入口 |
| `dashboard_assets/index.html` | 面向非技术观众的对话、任务过程、记忆变化和能力成长现场页面；技术证据默认折叠 |

## 6. 数据库

默认数据库为 `data/smartcare.db`，首次创建 `HealthRepository` 时自动建表。

### 6.1 用户与健康数据

- `sessions`
- `messages`
- `health_profile`
- `health_facts`
- `health_measurements`
- `medications`
- `checkups`
- `lifestyle_events`
- `reminders`
- `care_log`

### 6.2 动态能力数据

- `dynamic_capabilities`：能力名称、模板、版本、配置和激活状态；
- `capability_jobs`：后台创建或修订任务；
- `capability_build_events`：需求分析至热加载的逐阶段账本；
- `capability_state`：清单、计数器和声明式技能的个性化状态；
- `capability_usage`：调用、成功状态和用户反馈；
- `scheduled_events`：待触发、处理中、已触发或失败的调度事件；
- `notifications`：与输出设备无关的持久通知事件及兼容性汇总状态；
- `notification_deliveries`：每条通知在文本页面、语音等独立通道上的排队、送达和失败证据。

### 6.3 自进化与评估数据

- `agent_runs`
- `tool_calls`
- `agent_episodes`
- `episode_evaluations`
- `strategy_candidates`
- `replay_results`
- `strategy_versions`

不要直接删除或重建现有数据库验证新 schema。开发时优先使用临时数据库或新的测试数据库路径。

## 7. 环境要求与安装

- Windows PowerShell 为当前主要开发环境；
- Python 3.10 或更高版本；
- 核心功能没有第三方运行时依赖；
- 可选端侧功能需要 `numpy>=1.24`；
- 可选开发依赖包含 `pytest>=8.0`，当前主测试命令使用标准库 `unittest`。

推荐在项目根目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e .
```

如果不安装包，运行前设置：

```powershell
$env:PYTHONPATH="src"
```

## 8. 模型与 `.env` 配置

项目启动时读取根目录 `.env`，不会覆盖已经存在的进程环境变量。

### 8.1 普通会话模型

```env
SMARTCARE_MODEL_API_BASE=https://your-openai-compatible-provider.example/v1
SMARTCARE_MODEL_API_KEY=replace-me
SMARTCARE_MODEL_NAME=replace-me
SMARTCARE_TOOL_RESPONSE_POLISH=true
```

兼容别名：

- Base URL：`LLM_BASE_URL`
- API Key：`LLM_API_KEY` 或 `DASHSCOPE_API_KEY`
- Model：`LLM_MODEL`

普通模型负责开放式陪伴对话和证据约束的工具回复口语化。请求会显式设置 `thinking.type=disabled`，避免普通陪伴回复进入思考模式。

### 8.2 技能编程模型

```env
SMARTCARE_SKILL_MODEL_API_BASE=https://api.deepseek.com
SMARTCARE_SKILL_MODEL_API_KEY=replace-with-deepseek-key
SMARTCARE_SKILL_MODEL_NAME=deepseek-v4-flash
```

也可以使用 `DEEPSEEK_API_KEY` 提供密钥。技能模型启用：

```json
{
  "response_format": {"type": "json_object"},
  "thinking": {"type": "enabled"},
  "stream": true
}
```

技能模型只生成候选 JSON，不直接获得数据库、文件系统、网络或代码执行权限。专用三项配置不完整时，代码回退到普通模型。独立技能模型使用 SSE 持续读取推理进度，以 `finish_reason` 或 `[DONE]` 判断任务真正结束；120秒仅用于判定连接长期没有任何新数据，不是技能生成的总时限。

兼容旧科研报告时仍可临时启用：

```powershell
$env:SMARTCARE_DEMO_RELAXED_SKILL_REVIEW="true"
```

该开关只用于复现实验历史，不是当前正式流程的必要条件。正式流程本身已经把陪伴表达评价设为非阻断建议，同时始终保留结构校验、ToolRegistry 权限、DSL 白名单、沙箱、代码/命令/URL/密钥扫描、健康写入校验和急症短路。兼容开关还允许投影越权修订中的安全描述与新增测试，并要求当前请求通过确定性冒烟验证；它不得用于真实老人无人值守运行。

修改 `.env` 后需要重启 Python 进程；已经激活的动态能力实例本身不需要重启。

### 8.3 其他运行配置

| 变量 | 默认值 | 说明 |
|---|---:|---|
| `SMARTCARE_DB` | `data/smartcare.db` | 默认数据库路径 |
| `SMARTCARE_MAX_TURNS` | `6` | 智能体轮次上限配置 |
| `SMARTCARE_MAX_TOOL_CALLS` | `5` | 单请求最大工具调用数 |
| `SMARTCARE_CARE_COOLDOWN_HOURS` | `12` | 主动关怀冷却小时 |
| `SMARTCARE_EVOLUTION_MIN_EPISODES` | `3` | 策略提炼最少 Episode |
| `SMARTCARE_DEMO_RELAXED_SKILL_REVIEW` | `false` | 兼容历史演示报告的额外投影开关；正式流程无需开启，且不绕过执行安全边界 |
| `SMARTCARE_EVOLUTION_MIN_SUPPORT` | `0.6` | 策略候选最低支持率 |
| `SMARTCARE_WEATHER_ENABLED` | `true` | 是否启用固定天气适配器 |
| `SMARTCARE_WEATHER_TIMEOUT_SECONDS` | `8` | 单次天气服务请求超时秒数 |
| `SMARTCARE_BAIDU_SPEECH_API_KEY` | 空 | 板卡百度 ASR/TTS API Key；兼容 `BAIDU_API_KEY` |
| `SMARTCARE_BAIDU_SPEECH_SECRET_KEY` | 空 | 板卡百度 ASR/TTS Secret Key；兼容 `BAIDU_SECRET_KEY` |
| `SMARTCARE_AUDIO_CAPTURE_DEVICE` | 空 | ALSA录音设备；留空使用默认设备 |
| `SMARTCARE_AUDIO_PLAYBACK_DEVICE` | 空 | ALSA/PulseAudio播放设备；留空使用默认设备 |
| `SMARTCARE_AUDIO_PLAYBACK_BACKEND` | `auto` | `auto`、`aplay` 或 `paplay` |
| `SMARTCARE_AUDIO_ENERGY_THRESHOLD` | `800` | 本地语音起始能量阈值 |
| `SMARTCARE_AUDIO_VAD_BACKEND` | `auto` | 请求录音的人声检测后端；`auto`优先WebRTC，缺失时降级到`adaptive_energy` |
| `SMARTCARE_AUDIO_VAD_AGGRESSIVENESS` | `2` | WebRTC VAD 激进度，范围0至3；越高越倾向过滤非人声 |
| `SMARTCARE_AUDIO_VAD_NOISE_MULTIPLIER` | `2.8` | 自适应底噪降级的动态阈值倍率 |
| `SMARTCARE_AUDIO_MAX_WAIT_SECONDS` | `10` | 每轮等待用户开始说话的秒数 |
| `SMARTCARE_VOICE_SILENCE_FEEDBACK` | `true` | 唤醒后一直静音时播放一次自然提示，再回到唤醒状态 |
| `SMARTCARE_VOICE_TRANSCRIPT_FILTER_ENABLED` | `true` | 在进入 Agent 前过滤明确无意义的 ASR 转写 |

## 9. 运行方式

### 9.1 交互文本模式

```powershell
$env:PYTHONPATH="src"
python -m smartcare_agent --db data/smartcare.db --user demo_user
```

输入 `exit`、`quit` 或 `退出` 结束。

安装为可编辑包后也可以：

```powershell
smartcare-agent --db data/smartcare.db --user demo_user
```

### 9.2 单次请求

```powershell
python -m smartcare_agent --db data/smartcare.db --user demo_user --once "记录血压142/91"
```

JSON 输出：

```powershell
python -m smartcare_agent --db data/smartcare.db --user demo_user --once "最近血压趋势怎么样" --json
```

### 9.3 主动关怀检查

```powershell
python -m smartcare_agent --db data/smartcare.db --user demo_user --care
```

主动关怀不是每轮闲聊自动触发，生产部署应由外部调度器定期调用。

### 9.4 BM1684板卡语音模式

先检查声卡，不调用外部服务：

```bash
export PYTHONPATH=src
~/.local/bin/uv run --python 3.12 python -m smartcare_agent.voice_runtime --probe --json
```

播放约 0.35 秒的本地测试音，不调用 TTS：

```bash
~/.local/bin/uv run --python 3.12 python -m smartcare_agent.voice_runtime --speaker-test
```

配置 SmartCare 自己的百度语音凭证、讯飞 App ID、MSC 动态库和唤醒资源后，可以独立运行语音循环。BM1684 的旧宿主 glibc 不能直接加载现有讯飞 SDK，应按 `deploy/bm1684/README.md` 使用隔离运行镜像：

```bash
bash scripts/run_iflytek_dashboard_container.sh
```

正式后端启用后，先说“小康”，听到“我在呢，您慢慢说”后再讲需求。唤醒阶段的 16 kHz 单声道 PCM 只进入板卡本地讯飞 MSC，不调用百度 ASR、Agent、会话、记忆或技能链；命中后才录制并识别具体请求。若 SDK、授权或资源不可用且允许降级，系统会明确显示原因并使用原 ASR 文字门控；降级后仍支持“小康，五分钟后提醒我喝水”同句输入。ASR/TTS 仍为在线服务，因此系统不是完全离线语音系统。

若同时需要远程测试页面，应使用 11.1 的 `--board-voice` 方式让页面和语音共享同一个 `CareAgent`，不要另外启动第二个使用同一数据库的语音进程，以免产生重复调度器。

## 10. 对话示例

### 10.1 健康记录与查询

```text
记录一下，晨起血压146/92，空腹血糖126 mg/dL，体重126斤
最近血压趋势怎么样
我的空腹血糖统一用mmol/L回答
我现在吃氨氯地平，每天早上一片
我有什么过敏和既往情况
```

### 10.2 提醒与热能力

```text
2秒后提醒我喝水
把现在的提醒都告诉我
```

首次使用时，后台创建主动提醒能力；创建完成后立即激活。没有 `VoiceOutput` 时不会真实发声，但通知仍会在已连接的测试页面中作为主动文本消息出现；页面关闭时事件继续保留，重新打开后可以补显示。

### 10.3 清单和计数器

```text
请帮我创建一个采购清单
把牛奶加入采购清单
看看采购清单里还有什么

以后帮我统计每天喝水次数
我刚喝了一杯水
我又喝了2杯水
今天喝水多少次
```

### 10.4 未知技能

```text
请增加一个随手记功能，能保存我说的日常小事，以后我询问时再告诉我
请记一下，我今天给阳台的花浇水了
告诉我之前记的日常小事
这个功能需要改
```

### 10.5 天气查询

```text
今天天气怎么样？
深圳
```

从空技能库开始时，普通模型先判断该需求可以复用已注册的天气工具，随后把能力缺口交给独立技能模型。技能模型生成可复用声明式工作流，经沙箱、权限扫描和质量复核后热加载；如果原句已经包含城市，系统在同一轮继续执行查询，如果没有城市则由新技能自然追问。此时只保存原始问题、智能体追问和待补输入，不拼接完整历史；后续说“我在深圳”时，普通模型据此续接当前任务、匹配已安装技能并从本轮原话提取地点，不依赖固定天气正则。任务执行成功后，该短期上下文立即清除。

固定 Open-Meteo 适配器仍然存在，因为外部端点、超时和权限不能交给模型临时编造；固定的是底层受控接口，不是上层天气业务模板。技能只能调用注册工具，不能生成网络地址、驱动或额外账户权限。

## 11. Python 接入

```python
from pathlib import Path

from smartcare_agent import AgentRequest, create_default_agent

agent = create_default_agent(Path("data/smartcare.db"))
try:
    result = agent.run(
        AgentRequest(
            "记录血压142/91",
            user_id="demo_user",
            source="text",
        )
    )
    print(result.answer)
    print(result.intent.value, result.risk_level.value, result.latency_ms)
finally:
    agent.close()
```

必须调用 `agent.close()`，否则后台能力构建线程、提醒调度线程和 SQLite 连接可能无法及时关闭。

### 11.1 实时测试与进化观测台

测试台直接调用现有 `CareAgent.run()`，不是静态原型。浏览器提交请求后立即获得交互编号，后台单工作线程继续执行智能体；页面每秒读取 SQLite 审计状态，因此独立技能模型长时间生成候选时，仍可持续查看能力任务、构建事件和最终成功或失败状态。后台调度产生的通知也通过同一状态接口进入对话区，页面展示后调用受用户隔离保护的确认端点，把 `text` 通道标记为已送达；这不会冒充语音播报。

BM1684 建议只监听回环地址：

```bash
export PYTHONPATH=src
~/.local/bin/uv run --python 3.12 python -m smartcare_agent.dashboard \
  --db data/dashboard_live.db \
  --host 127.0.0.1 \
  --port 8765
```

需要从完全空白的数据状态开始专家演示时，使用测试专用启动脚本：

```bash
SMARTCARE_DEMO_RELAXED_SKILL_REVIEW=1 bash scripts/start_fresh_dashboard.sh
```

该脚本通过 `--fresh-start` 显式触发清理：先把目标数据库完整备份到 `test_artifacts/full_reset_backup/`，再清空会话、消息、健康档案、长期事实、健康指标、用药、体检、生活方式、提醒、通知及分通道交付记录、关怀记录、动态技能、技能状态、调度、运行、Episode和策略进化数据，最后启动测试台。数据库结构和 `.env` 不会被删除。核心 Dashboard 命令本身不会隐式清理；直接使用 `--fresh-start` 时还必须提供固定确认词，避免正式服务误操作。

当前 BM1684 测试容器启动脚本 `scripts/run_iflytek_dashboard_container.sh` 默认显式传入技能专用清理参数。每次通过该脚本重启时，会清空动态技能、构建事件、使用记录、技能状态、提醒记录、待执行调度和技能/提醒通知，但保留普通会话、健康档案、长期记忆、健康指标、Episode 与策略数据。因此每次都可以观察提醒或未知技能从零创建。若未来切换到需要持久保留技能的长期运行环境，启动脚本前显式设置 `SMARTCARE_CLEAR_SKILLS_ON_START=false`。

本机建立 SSH 隧道后打开页面：

```powershell
ssh -L 8876:127.0.0.1:8765 linaro@192.168.31.100
```

访问 `http://127.0.0.1:8876/`。若只验证页面和本地确定性链路，启动时增加 `--offline`；该模式显式注入 `NullTextModel`，不会发起真实模型调用。未增加 `--offline` 时，页面显示的是模型配置状态，只有提交对话后才可能发生真实调用；是否实际调用独立技能模型必须结合本轮能力构建事件判断。

页面默认只讲清楚“用户说了什么、智能体做了什么、记住了什么、学会了什么”，工具证据、能力构建事件、模型角色和安全边界折叠在专家核验区。它不提供删除技能、放宽安全扫描、设备控制或高风险管理按钮，也不会返回任何 API Key。字段来源和专家展示流程见 [实时测试与进化观测台](docs/TEST_DASHBOARD.md)。

### 11.2 板卡语音与测试台共同运行

BM1684 没有浏览器。浏览器页面只通过 SSH 转发观察结果，麦克风采集和扬声器播放都发生在板卡：

```bash
bash scripts/run_iflytek_dashboard_container.sh
```

正式语音流程为 `讯飞MSC本地唤醒 → 播放唤醒回应 → ALSA请求录音 → WebRTC VAD人声与端点判断（自适应底噪兜底）→ 百度ASR → 转写质量过滤 → SafetyTriage → CareAgent → 百度TTS → ALSA/PulseAudio播放 → 恢复本地唤醒`。WebRTC 使用20毫秒 PCM 帧；录音仍保留0.35秒预录缓冲，连续静音达到1.0秒后收束。唤醒后10秒没有检测到有效人声时，只播放一次“没有听到”的本地提示，随后回到等待“小康”，不调用 ASR、Agent 或模型，也不创建会话。普通请求只有在转写完成并经过固定安全筛查后，才播放较短的“好的，我听到了，您稍等”；该固定话术与 `CareAgent` 工作并行，结束后仍保证先受理、后回答。首次声明式技能合成不再阻塞板卡语音轮次：智能体先给出明确受理答复，技能模型继续在后台生成、测试和热加载，最终成功或失败仍通过通知队列和已连接的语音输出主动告知。唤醒、受理、静音和杂音提示的音频在当前进程内缓存，生成式健康回答不缓存。播放前才暂停本地唤醒录音，网络合成阶段不占用录音设备。页面按一秒刷新显示“待唤醒、录音中、工作中、回答中”，后端同时提供ASR、Agent、TTS合成和播放分段耗时。播放系统语音或后台提醒前会暂停本地唤醒录音，避免机器人听到自己的扬声器；播放结束后恢复。唤醒只决定何时开始请求录音，不替代任务理解；纯语气词、重复拟声和常见 ASR 幻觉在 Agent 之前丢弃，不写入会话、记忆、Episode 或技能记录，也不调用模型。短急症词和带真实内容的短句仍会放行；急症转写不会先播放普通受理话术，而是直接进入固定急症短路。原始录音只在内存中处理，不默认保存 WAV 文件。测试页只有在完成过实际播放后才显示输出已验证；SDK 初始化成功不能冒充已经真实唤醒或发声。

板卡容器只读挂载宿主机 `/etc/localtime`。这样“晚上7点”等本地钟点按板卡所在时区调度，不会因为容器默认使用 UTC 而偏移八小时。当前仍未实现按用户分别保存的时区字段，多地区用户和夏令时处理仍属于限制。

## 12. 测试

### 12.1 自动化测试

这些测试不应调用真实外部模型：

```powershell
$env:PYTHONPATH="src"
python -m unittest discover -s tests -v
```

单元测试会同时显式注入普通测试模型和技能测试模型，避免测试机已经填写的 `.env` 把固定桩替换为真实独立技能模型。`create_default_agent(..., skill_model=...)` 可用于测试或受控部署中的明确依赖注入；未显式传入时，生产运行仍按 `.env` 选择独立技能模型或回退普通模型。

当前预期：

```text
Ran 121 tests
OK
```

主要覆盖：

- 指标抽取与异常值拒绝；
- 健康工具、记忆和跨会话查询；
- 急症固定短路；
- 工具回复口语化事实校验；
- 模型断连与本地降级；
- 首次提醒经独立技能模型合成、沙箱、多轮用户模拟、权限扫描、热加载后再调度，后续请求命中已安装技能；
- 页面先回应、提醒技能后台继续构建，以及用户请求时间戳早于能力完成通知；
- 清单、计数器和声明式技能；
- 恶意代码字段拒绝；
- `health:read` 越权写入拒绝；
- 用户反馈触发版本升级；
- 普通模型与技能模型隔离；
- 显式技能模型注入不被 `.env` 覆盖，离线测试不会误触发真实技能模型；
- 普通模型对已安装声明式技能的自然改写语义命中；
- 拒绝模型选择未注册技能或动作；
- 技能创建同步等待成功/失败终态，并在当前轮明确反馈；
- 无真实语音适配器时只报告通知入队；
- 板卡固定录放命令、固定百度ASR/TTS端点、语音普通轮次和急症不播普通受理话术；
- 普通模型关闭思考模式、技能模型保持思考模式；
- DeepSeek JSON、思考模式与 SSE 流式请求体；
- 持续读取技能模型进度并等待显式结束信号，半截流响应安全拒绝；
- 正式流程把普通表达建议记录为 `quality_advisory`，不会因此否决已通过硬验证的技能；
- 陪伴体验连续提出修订达到上限时，只激活最近一次已经完整验证的工作流，不采用未经复测的新候选；
- 兼容演示开关丢弃模型越权修订、保留执行边界并要求当前请求通过确定性冒烟验证；
- 提醒模型直译事项与时间、无契约字段依赖、无效时间拒绝和“点钟”规则兜底回归；
- 陪伴体验共创发现实质问题后进入下一轮，并对新候选重新执行沙箱与权限扫描；纯文案建议不阻断激活。
- 天气错误候选在“缺城市→补充深圳”的虚构用户多轮任务模拟中被拒绝并自动修订；旧错误天气技能在启动审计中停用。
- 天气缺参后只保留原始问题、智能体追问和待补输入，支持“我在深圳”等下一轮续接；上下文按用户和会话隔离、10分钟过期、成功后清理，且回答模型遗漏原始带伞诉求时回退到确定性事实稿。
- 测试台异步提交、持续刷新、新会话保持、急症链路观测和敏感字段脱敏。
- 无语音适配器时提醒进入页面文本消息、显示确认具备用户隔离、语音与文本交付证据相互独立。
- 技能专用启动清理会删除动态能力、构建记录、技能状态、提醒调度和相关通知，同时保留会话、健康档案与普通关怀通知。

### 12.2 真实模型测试

以下脚本会访问外部 API、产生延迟并可能产生费用。只有在获得授权、确认测试数据为虚构且密钥配置正确后执行：

| 脚本 | 目的 |
|---|---|
| `tests/live_text_dialogue.py` | 基础模型连通性与对话 |
| `tests/live_health_context.py` | 结构化健康上下文 |
| `tests/live_long_conversation.py` | 长对话与跨轮记忆 |
| `tests/live_extended_conversation.py` | 扩展多轮场景 |
| `tests/live_grounded_tool_polish.py` | 证据约束工具口语化 |
| `tests/live_warmth_safety_test.py` | 人文关怀与安全边界 |
| `tests/live_dynamic_capability_evolution.py` | 提醒能力创建、热加载与语音通知 |
| `tests/live_elderly_home_scenarios.py` | 41轮老人居家综合测试 |
| `tests/live_unknown_skill_pipeline.py` | 未知技能合成、沙箱、热加载和真实使用 |
| `tests/live_scheduled_task_skill.py` | 从空状态由独立技能模型创建定时任务声明式技能，并核验完整验证链、时间和调度账本 |
| `tests/live_skill_creation_stability.py --trials N` | 顺序执行 N 个相互隔离的真实技能创建样本，分开统计最终成功率、首候选通过率、候选修订、未形成候选的模型重试和长尾时延 |
| `tests/live_weather_skill_creation_stability.py --trials N` | 顺序执行 N 个相互隔离的真实天气技能创建样本，逐轮验证“追问地点→补充城市→工具证据→带伞回答→任务上下文清理” |
| `tests/live_relative_reminder_timing.py --trials 3` | 从 0 技能顺序创建三次“五分钟后”提醒，等待实际通知并比较请求时间、技能完成时间、计划时间和触发时间 |
| `tests/live_expert_simulated_dialogues.py` | 使用隔离临时数据库执行27轮虚构老人多场景真实模型对话，同时核对记忆、健康数据、用药、急症、提醒、天气、清单、计数、技能阶段和端到端时延 |

定时任务展示案例：

```powershell
$env:PYTHONPATH="src"
python tests/live_scheduled_task_skill.py
```

`tests/live_scheduled_task_skill.py` 使用虚构请求“晚上7点钟提醒我下楼散步”，记录测试前技能数、能力任务终态、普通模型提醒理解、独立技能模型一次联合返回的能力规划与工作流、`plan_workflow_validation`、隔离沙箱、虚构用户多轮模拟、权限扫描、延后体验复核、确定性时间校验、实际调度时间和调度账本。脚本明确区分模型已配置、进入调用边界和收到真实返回；旧报告中的提醒种子快捷路径、契约审查与演示门槛只用于历史失败溯源，不代表当前实现。

2026-08-17 03:04 的最新真实模型复测从 0 个技能开始，普通模型调用 3 次、独立技能模型调用 1 次；总耗时 96.213 秒，能力构建 94.851 秒，标题为“下楼散步”，一次性调度为 `2026-08-17T19:00:00+08:00`。此前 02:48 的通过轮需要 4 次技能模型调用、总耗时 251.358 秒；更早的 464.416 秒失败则暴露了体验建议覆盖确定性错误后路由膨胀的问题。当前注册工具类技能在本地完整验证通过后立即热加载，体验复核延后；验证失败仍以确定性错误优先并重跑全部检查。

同日 03:16–03:37 的历史 10 轮顺序稳定性测试曾得到最终技能创建 10/10 成功，首次候选直接通过 8/10。最新 15:26 的同请求 10 轮复测则得到最终创建与调度 **9/10**、首次候选直接通过 **7/10**；共 14 次独立技能模型请求形成 11 个候选、其中 2 次候选修订、3 次未形成候选的模型重试。唯一失败轮在 14.350 秒内未收到可验证候选，因而未热加载或调度。端到端均值 110.847 秒、中位数 100.063 秒、P90 204.118 秒、范围 14.350–251.994 秒。该差异说明不能只引用单个历史批次作为稳定性结论：当前证据支持“有限修订且模型有返回时大多可成功”，不支持“每次都能创建”或“时延稳定”。

10:23 的联合规划复测中，独立技能模型在一次响应内返回 `plan + workflow`，首候选直接通过；规划声明的 `set_health_reminder`、`health:write` 和 `title/schedule/note` 均与平台工具目录及实际工作流一致。技能模型仅调用 1 次，联合生成耗时 102.906 秒，总耗时 111.903 秒。随后 10:38–11:13 的 20 轮联合规划稳定性测试得到最终创建 20/20、首候选直接通过 15/20、规划一致性与契约完整 20/20；28 次技能模型请求形成 25 个候选，其中 5 次候选修订、3 次请求未形成候选。该结果仍只覆盖同一标准任务，不代表开放任务成功率。

独立技能模型的未知任务合成仍由 `tests/live_unknown_skill_pipeline.py` 验证。该脚本会在专用配置完整时使用独立技能模型，否则才回退普通模型，并分别记录配置完整性、是否回退、是否真正收到独立模型响应，以及工作流是否通过沙箱与安全扫描。历史成功专项中，独立模型约19.9秒返回候选；2026-08-15 21:45 的旧非流式复测曾在62.34秒后读取超时。流式机制已在定时任务质量审查中确认收到真实返回，但未知工作流合成脚本尚未用新机制重新执行，不能据此推断其端到端结果。

### 12.3 重要测试报告

- [板卡语音时延与前端四态优化](test_artifacts/board_voice/VOICE_LATENCY_AND_STAGE_OPTIMIZATION_20260816.md)
- [板卡语音VAD与静音反馈优化](test_artifacts/board_voice/VOICE_VAD_OPTIMIZATION_20260816.md)
- [提醒语义契约移除与真实模型复测](test_artifacts/scheduled_task_skill/REMINDER_CONTRACT_REMOVAL_AUDIT_20260816.md)
- [首次提醒声明式技能生成改造与真实模型复测](test_artifacts/scheduled_task_skill/REMINDER_MODEL_GENERATED_REDESIGN_20260817.md)
- [注册工具技能快速路径与真实时延复测](test_artifacts/scheduled_task_skill/REGISTERED_TOOL_FAST_PATH_20260817.md)
- [独立技能创建 10 次真实稳定性测试](test_artifacts/scheduled_task_skill/SKILL_CREATION_STABILITY_10_RUNS_AUDITED_20260817_034147.md)
- [CapabilityPlan 与 Workflow 单次联合生成实现及真实验证](test_artifacts/scheduled_task_skill/CAPABILITY_PLAN_JOINT_GENERATION_20260817.md)
- [定时提醒技能 10 次最新真实稳定性测试](test_artifacts/scheduled_task_skill/SKILL_CREATION_STABILITY_10_RUNS_20260817_152638.md)
- [联合规划版技能创建 20 次真实稳定性测试](test_artifacts/scheduled_task_skill/SKILL_CREATION_STABILITY_20_RUNS_AUDITED_20260817_111753.md)
- [五分钟相对提醒 3 轮真实到期测试](test_artifacts/scheduled_task_skill/RELATIVE_REMINDER_5MIN_3_RUNS_20260817_114843.md)
- [模拟老人27轮专家演示真实模型审计](test_artifacts/dialogues/expert_simulated_dialogues_audited_20260817_121549.md)
- [天气技能精简上下文 10 次最新真实稳定性测试](test_artifacts/weather/WEATHER_SKILL_CREATION_STABILITY_10_RUNS_20260817_155946.md)
- [天气技能精简上下文第一次真实两轮测试](test_artifacts/weather/weather_context_followup_20260817_143951.md)
- [天气技能精简上下文第二次真实两轮测试](test_artifacts/weather/weather_context_followup_20260817_144327.md)
- [定时提醒技能非阻断模型审查真实测试](test_artifacts/dashboard/reminder_relaxed_review_live_20260816.md)
- [定时提醒体验共创解耦真实测试](test_artifacts/dashboard/reminder_experience_decoupling_live_20260816.md)
- [提醒文本交付解耦与BM1684页面验证](test_artifacts/dashboard/notification_text_delivery_20260816.md)
- [实时测试与进化观测台离线浏览器验证和BM1684回归](test_artifacts/dashboard/dashboard_smoke_20260816.md)
- [BM1684板卡语音接入与硬件验证](test_artifacts/board_voice/BOARD_VOICE_BRINGUP_20260816.md)
- [BM1684语音杂音转写过滤验证](test_artifacts/board_voice/VOICE_NOISE_FILTER_20260816.md)
- [清空全部动态技能后的完整多轮测试](test_artifacts/skill_reset_full_20260815/SKILL_RESET_FULL_REPORT_20260815_2000.md)
- [清空全部技能后的最新重新测试](test_artifacts/skill_reset_full_20260815/SKILL_RESET_RETEST_20260815_2147.md)
- [技能语义命中与终态等待验证汇总](test_artifacts/skill_semantic_wait_20260815/SKILL_SEMANTIC_WAIT_REPORT_20260815_2040.md)
- [定时任务技能原始真实测试](test_artifacts/scheduled_task_skill/scheduled_task_skill_20260815_204635.json)
- [技能模型流式返回但安全修订被拒绝](test_artifacts/scheduled_task_skill/scheduled_task_skill_20260815_224542.json)
- [科研演示模式定时任务创建与次日19:00调度成功](test_artifacts/scheduled_task_skill/scheduled_task_skill_20260815_225547.json)
- [清空技能后的科研演示模式重复成功测试](test_artifacts/scheduled_task_skill/scheduled_task_skill_20260815_230236.json)
- [Hermes启发的v3设计与离线测试隔离修复](test_artifacts/skill_evolution_v3/HERMES_V3_AND_TEST_ISOLATION_20260815_2128.md)
- [独立技能模型与普通模型语义命中成功报告](test_artifacts/unknown_skill_pipeline/unknown_skill_pipeline_20260815_203617.md)
- [BM1684 非真实语音完整测试汇总（2026-08-15 晚间）](test_artifacts/remote_full_20260815/REMOTE_FULL_TEST_20260815_1915.md)
- [普通模型关闭思考后的连续对话](test_artifacts/remote_full_20260815/live_text_dialogue_thinking_disabled.json)
- [普通模型关闭思考后的健康上下文与诊断拒绝](test_artifacts/remote_full_20260815/live_health_context_thinking_disabled.json)
- [36轮扩展对话本轮报告](test_artifacts/remote_full_20260815/extended_dialogue/extended_dialogue_20260815_190732.md)
- [41轮老人居家本轮报告](test_artifacts/remote_full_20260815/elderly_home/elderly_home_20260815_191341.md)
- [独立技能模型超时失败报告](test_artifacts/unknown_skill_pipeline/unknown_skill_pipeline_20260815_190944.md)
- [41轮老人居家最终审计报告](test_artifacts/elderly_home/elderly_home_audited_20260815_004545.md)
- [老人居家测试迭代索引](test_artifacts/elderly_home/INDEX.md)
- [工具口语化真实测试](test_artifacts/grounded_tool_polish/grounded_tool_polish_20260815_000238.md)
- [动态提醒能力专项测试](test_artifacts/dynamic_capabilities/dynamic_capability_20260815_003022.md)
- [历史未知技能成功报告](test_artifacts/unknown_skill_pipeline/unknown_skill_pipeline_20260815_161319.md)
- [36轮扩展对话索引](test_artifacts/dialogues/INDEX.md)

失败报告不要删除。它们记录了连接中断、DSL 缺少 `append/list`、沙箱变量不完整和自然语言断言过窄等真实迭代过程，适合用于论文失败案例分析。

## 13. 安全约束：后续修改不得破坏

1. `SafetyTriage` 必须先于模型、动态技能和普通工具执行。
2. 急症场景不能经过大模型润色，不能因为“温馨”弱化急救提示。
3. 健康数值必须先由 `MetricPipeline` 校验，再写入数据库。
4. 工具回复的大模型只能改写事实稿，不能新增数值、阈值、频次、剂量、诊断或未来承诺。
5. 用药不确定时不能建议用户凭助手记录重复服药。
6. 动态技能不能执行 `eval`、`exec`、import、Shell 或任意生成代码。
7. 声明式 `tool.call` 只能调用注册工具，并满足读写权限。
8. 动态技能新版本必须重新经过沙箱与安全扫描。
9. 未提供真实 `VoiceOutput` 时，不能对外宣称机器人已经发声；可以说明通知已入队，或在 `text` 交付证据完成后说明页面已经显示。
10. `.env` 和密钥不得写入测试报告或日志。

## 14. 如何继续扩展

### 14.1 添加健康工具

1. 在 `tools.py` 实现处理函数；
2. 通过 `ToolSpec` 注册到 `create_health_tool_registry()`；
3. 在 `planner.py` 添加明确的意图到工具路由；
4. 在 `responder.py` 添加确定性事实稿；
5. 补充成功、失败、无数据和安全边界测试；
6. 如果允许声明式技能调用，更新读写权限分类。

不要只注册工具却让大模型猜测何时调用。

### 14.2 添加声明式 DSL 操作

1. 更新 `ALLOWED_OPERATIONS`；
2. 更新技能合成 schema 提示；
3. 在 `SkillSecurityScanner` 校验字段与权限；
4. 在 `WorkflowSandbox` 提供不触碰真实数据的桩行为；
5. 在 `WorkflowRuntime` 实现实际解释；
6. 增加越权、恶意字段、沙箱失败和真实运行测试。

安全扫描、沙箱和运行时必须同时理解一个新操作，不能只改其中一处。

### 14.3 添加新的种子模板

1. 在 `capabilities.py` 的 `TEMPLATE_CATALOG` 登记；
2. 增加需求识别、配置验证和激活配置；
3. 保证模板实例状态按 `user_id + capability_name` 隔离；
4. 支持创建成功与失败语音通知；
5. 验证无需重启和进程恢复。

### 14.4 接入外部设备或账号

当前声明式技能不能自行获得新网络、硬件或账号权限。正确顺序是：

1. 人工开发并验证设备/服务适配器；
2. 明确凭证存储、权限和失败语义；
3. 注册为受控工具；
4. 再允许声明式技能组合调用。

不要让模型直接生成 URL、驱动代码或账号操作。

## 15. 已知限制和技术债

- 2026-08-17 的27轮真实口语模拟发现，“每天早上吃一片氨氯地平”和其后的“记不清吃没吃”可能因缺少显式“药”字而被路由为闲聊；模型虽可能口头劝阻，却没有调用用药安全工具，甚至可能虚构“联系医生”动作。用药意图仍需覆盖药名与对话续接，且无工具写入时必须阻止“已经记下”声明；
- 同一测试中，“刚摔倒，现在越来越困”未命中固定急症短路，而“摔倒后越来越困”和胸痛伴呼吸困难已有单元测试覆盖。SafetyTriage 仍需补充语序、连接词和口语变体的等价急症表达，修复前不能用于无人值守真实老人场景；
- 天气声明式技能已用精简任务上下文在 10 轮真实复测中完成 8 次工作流创建与工具查询、7 次完整两轮闭环；2 次独立技能模型未返回候选而安全失败，1 次首轮采用了泛化的“无法直接看天气”话术、没有明确追问城市。需继续优化创建完成后的首轮回复，并针对模型空返回测量网络、网关和服务端原因；
- 已安装声明式技能选择目前会先于清单、计数器的本地状态操作；27轮测试中一次喝水计数查询因此耗时约20.6秒。应增加会话任务续接和低成本本地能力优先级，同时保留大模型对开放技能的语义命中；
- 独立技能模型已改用流式进度和服务端结束标志判断完成；首次提醒也进入声明式工作流合成与复核。对缺少具体时间的自然追问率、技能合成成功率和端到端时延仍需真实模型专项量化，不能用于真实老人无人值守运行；
- 早期远端全量测试曾观察到能力构建线程与仓库关闭之间的 SQLite 竞态；最新 BM1684 68 项复测未复现，但关闭顺序仍需专项压力回归；
- 已安装声明式技能优先由普通模型语义选择，清单、计数器等种子模板的创建识别和部分普通意图分类仍使用规则；
- 声明式工作流使用安全内置提取器，暂不能生成任意参数解析逻辑；
- 沙箱是解释器级内存干运行，不是操作系统级容器；
- 提醒调度器运行在当前 Python 进程中，不适合作为多实例生产级分布式调度器；
- SQLite 适合原型和单机实验，生产多实例需要重新设计并发和迁移机制；
- 讯飞 MSC 本地唤醒已经完成板卡动态库、授权资源、会话与持续 arecord 监听验证；请求录音已加入 WebRTC VAD 与自适应底噪兜底，但声学命中率、误唤醒/小时、远场噪声、VAD漏检率和真实扬声器可闻性仍需现场实验；ASR/TTS 继续依赖在线百度适配器；
- 主动关怀阈值是科研原型规则，不能表述为经过临床验证；
- 药物相互作用没有接入可信药理数据库，只能整理待核对药物清单；
- 当前没有完整用户身份、授权、审计主体和高风险操作确认模型；
- SG200X 目录仍只定义 TPU 唤醒部署边界，未完成真实 TPU 编译和硬件指标测试；当前正式板卡唤醒使用讯飞 MSC CPU SDK，不应与 SG200X TPU KWS 混为一谈；
- 能力反馈目前通过“最近使用能力”关联，复杂并发对话需要显式能力引用机制；
- 动态能力任务失败后会保留记录并通知，但没有自动无限重试，避免成本失控和重复副作用。
- 当前 `dynamic_capabilities` 只保留同名技能的最新配置，版本号会递增但旧配置会被覆盖，尚不能可靠回滚；
- 当前没有技能 provenance、maintenance policy、pin、stale/archive、Curator、Bundle 和定时依赖预检；
- 提醒不再使用旧语义契约或快捷种子模板；清单、计数器和部分普通意图分类仍使用规则，提醒及其他未知任务继续使用受控声明式路由；
- 提醒模型不可用时仍会回退到规则解析器；该回退只用于可用性，复杂口语覆盖率仍需单独评估，不能据此声称语义理解完全解决；

## 16. 接手清单

其他智能体或开发者开始修改前，建议依次完成：

1. 阅读本 README；
2. 阅读 [总体架构](docs/ARCHITECTURE.md)；
3. 阅读 [能力成长机制](docs/CAPABILITY_EVOLUTION.md)；
4. 阅读 [Hermes 启发的技能进化 v3](docs/HERMES_INSPIRED_SKILL_EVOLUTION_V3.md)；
5. 只查看 `.env` 键名，不输出密钥；
6. 确认 `SMARTCARE_SKILL_MODEL_API_KEY` 是否已填写；
7. 使用 Python 3.12 执行 `python -m unittest discover -s tests -v`，当前基线应为121项通过；
8. 查看最近失败与成功报告，不删除历史证据；
9. 修改前确认是否触及急症、用药、健康写入或动态权限边界；
10. 修改后先跑相关单元测试，再跑全量测试；
11. 真实 API 测试必须使用虚构数据并获得授权；
12. 更新 README 中的测试数量、已知限制和最新报告链接；
13. 不要把“模型生成候选”描述为“模型可直接执行代码”。

### 16.1 下一步推荐顺序

1. 按 v3 Phase 1 增加 provenance、maintenance policy、不可变版本、snapshot 和 rollback，同时保持 DSL 不变；
2. 为工作流合成增加有限次数的 JSON 修复重试，但不能绕过安全扫描；
3. 建立 Level 0 技能索引并评估渐进式加载的命中率、上下文长度和时延；
4. 继续量化普通模型对“点钟”“提醒我喝水”等提醒表达的理解质量，并扩展独立技能模型生成工作流后的虚构用户多轮模拟覆盖；
5. 增加更多未知任务集合，统计合成成功率、沙箱通过率、错误晋级率和端到端时延；
6. 以 dry-run 方式实现 Curator、pin、stale/archive 和定时任务引用保护；
7. 设计生产级语音队列、持久调度服务和依赖 preflight；
8. 再设计经过权限审计的外部设备与服务适配器。

## 17. 常见排查

### `ModuleNotFoundError: smartcare_agent`

```powershell
$env:PYTHONPATH="src"
```

或执行 `python -m pip install -e .`。

### 技能模型没有使用 DeepSeek

确认三项均非空，并启动新进程：

```text
SMARTCARE_SKILL_MODEL_API_BASE
SMARTCARE_SKILL_MODEL_API_KEY 或 DEEPSEEK_API_KEY
SMARTCARE_SKILL_MODEL_NAME
```

### 未知技能创建失败

查询：

- `capability_jobs.error`
- `capability_build_events`
- `notifications`

常见原因包括模型断连、返回非 JSON、引用未知工具、缺少权限、包含禁止字段、沙箱占位符错误或任务超出当前 DSL。

### 提醒保存了但没有声音

先检查 `scheduled_events` 是否进入 `fired`，再检查 `notifications` 和 `notification_deliveries`。`text=delivered` 只表示页面已经展示，`voice=delivered` 才表示语音适配器报告播报成功。没有 `VoiceOutput` 时页面仍应显示文本通知；若页面未打开，文本交付保持排队并在下次打开时补显示。

### 模型断连后健康摘要变成泛化回答

当前 `ResponseGenerator._context_health_summary()` 已提供结构化本地降级。修改回答生成器时应保留此路径并运行对应回归测试。

## 18. 论文与研究资料

- [代码架构](docs/ARCHITECTURE.md)
- [对话驱动能力成长机制](docs/CAPABILITY_EVOLUTION.md)
- [面向论文的对比问题与量化指标](docs/FRAMEWORK_COMPARISON_QUESTIONS.md)
- [SG200X部署边界](deploy/sg200x/README.md)
- [第十届集创赛算能企业命题](第十届集创赛企业命题_算能.md)

论文中可以声称系统具备可持久化、可计算、可追溯、可约束和可评估的健康信息管理及声明式能力成长机制；不能仅凭当前规则与测试声称具备临床诊断有效性、任意代码自编程能力或完整生产安全认证。
