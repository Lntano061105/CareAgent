# SmartCare Constrained Skill Evolution v3

## 1. 文档状态

本文给出 SmartCare Agent 技能扩展与进化模块的下一阶段架构设计。设计借鉴 Hermes Agent 的渐进式技能加载、经验学习、技能包、生命周期整理、定时任务预检、快照与回滚等公开思想，但不复制 Hermes 的开放式代码执行能力。

本文必须与“当前已实现能力”区分阅读：

- 当前仓库已经实现声明式工作流合成、Schema/权限扫描、内存沙箱、版本号递增、热加载、构建事件、使用记录、用户反馈触发修订，以及最多三轮的候选测试—陪伴体验共创—受限修订闭环；纯表达建议不阻断通过硬验证的候选；
- 提醒已删除旧 `schema v2` 语义契约和新建快捷模板；普通模型理解事项与时间，独立技能模型生成受限工作流，确定性时间服务负责最终校验与调度；
- 当前 `dynamic_capabilities` 只保存同名技能的最新配置，旧版本配置会被覆盖，尚不具备完整不可变版本历史和一键回滚；
- 当前普通模型会在已激活声明式技能中做受限语义选择，但候选仍一次性包含较完整的动作摘要，尚未实现三级渐进式加载；
- 当前尚未实现技能来源、维护权、pin、stale/archive、Curator、依赖预检、技能包组合和版本收益评价；
- 因此，本文第 4 节以后描述的是目标架构与迁移方案，不能在论文中写成已经完成的工程结果。

## 2. 借鉴来源与适配原则

Hermes Agent 的公开技能机制把技能视为按需加载的程序性记忆，并形成“从经验学习—持久化—复用—整理—修订”的闭环。对 SmartCare 有价值的思想包括：

1. **Progressive disclosure**：先暴露名称、描述和类别，命中后再加载完整技能，引用资料继续按需加载；
2. **Skill package**：主技能与 references、templates、examples、assets 等资源形成完整包，迁移和合并时保持包完整性；
3. **Learn/merge**：从当前对话或资料生成技能，新资料优先合并到同主题技能，避免同义技能无限增长；
4. **Conditional activation**：根据工具、工具集、平台和配置条件决定技能是否可用；
5. **Curator**：按使用、修订和时间统计管理 active、stale、archived 生命周期，支持 pin、restore、dry-run、backup 和 rollback；
6. **Cron preflight**：无人值守任务执行前检查模型、凭证、技能依赖、交付目标和配置完整性，配置不足时阻断且不产生模型费用；
7. **Provenance boundary**：用户创建、系统生成和管理者安装的技能具有不同维护权限，不能根据使用行为猜测作者或自动改变所有权。

公开参考：

- Hermes Agent：<https://github.com/NousResearch/hermes-agent>
- Skills：<https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/skills.md>
- Curator：<https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/curator.md>
- Memory：<https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/memory.md>
- Cron：<https://github.com/NousResearch/hermes-agent/blob/main/website/docs/user-guide/features/cron.md>

### 2.1 明确拒绝照搬的能力

SmartCare 不引入以下 Hermes 式开放边界：

- 任意 Python、JavaScript、Shell、import、eval 或 exec；
- 模型直接编辑并执行运行文件；
- 任意文件系统读写或外部目录安装；
- 模型临时生成 URL、驱动、账户接口或设备控制代码；
- 从普通对话自动获得网络、硬件、账号、付费服务或医疗权限；
- 前景会话模型绕过工具注册表直接执行动作。

SmartCare 吸收的是“技能作为可治理程序性记忆”的闭环思想，而不是开放式自编程执行环境。

## 3. 设计目标

v3 需要同时解决五类问题：

1. 技能数量增加后，全部工作流进入模型上下文会造成延迟、误命中和上下文污染；
2. 同名技能只覆盖保存最新配置，缺少不可变版本、快照和可靠回滚；
3. 用户明确创建的技能与系统自主整理的技能没有维护权区分；
4. 长期不使用、重复或持续失败的技能缺少可恢复的生命周期治理；
5. 定时任务引用动态技能时，缺少执行前依赖与交付预检。

v3 的总体目标是：在不扩大 DSL、工具和健康权限边界的前提下，使技能具备可发现、可组合、可评估、可维护、可恢复和可审计的完整生命周期。

## 4. 总体架构

```text
用户请求
→ SafetyTriage
→ Skill Discovery Index（仅摘要）
→ 普通模型受限选择候选
→ 按需加载能力说明
→ 依赖与权限预检
→ 普通模型理解当前请求
→ 确定性 DSL / 注册工具执行
→ 结构化证据与事实稿
→ 陪伴式润色与一致性保护
→ 输出、使用遥测与审计

未知需求或明确修订
→ 能力缺口分析
→ 工具、技能与 Bundle 检索
→ 生成 Skill Package 候选
→ Schema 校验
→ 权限与危险字段扫描
→ 隔离沙箱与攻击样例测试
→ 版本快照
→ 隔离区观察
→ 激活或失败关闭
→ 终态通知用户

后台维护
→ 读取使用、失败、反馈和重复度统计
→ 确定性生命周期判断
→ 生成 patch / merge / archive 候选
→ dry-run 与审计报告
→ 按维护权自动执行安全状态迁移，或等待用户/管理者批准
```

## 5. 六个核心组件

### 5.1 Skill Discovery Index

索引只保存运行时选择技能所必需的 Level 0 摘要：

- `capability_name`、显示名称和简短描述；
- 可选动作名称及一句话说明；
- 领域标签与适用场景；
- 所需权限摘要；
- 工具、平台和配置依赖摘要；
- 生命周期状态、当前版本和是否可调度；
- 少量去指令化自然表达示例。

渐进式加载分为三级：

| 级别 | 加载内容 | 使用时机 |
|---|---|---|
| Level 0 | 名称、描述、领域、动作摘要、依赖状态 | 每轮技能候选检索 |
| Level 1 | 完整动作、槽位、歧义策略、权限、执行路由、表达锚点 | 技能被选为候选后 |
| Level 2 | 参考资料、示例集、迁移说明和测试集 | 合成、修订或特定动作确有需要时 |

普通模型只能在 Level 0 返回的候选中选择；运行时再加载 Level 1 并校验动作、槽位、权限和来源。Level 2 资料不得作为可执行指令保存，也不得覆盖平台系统边界。

### 5.2 SmartCare Skill Package

SmartCare 使用逻辑技能包，不要求允许模型写入可执行目录。技能包可以持久化为数据库中的不可变 JSON 文档与受控引用，建议结构如下：

```text
manifest
├── identity：名称、版本、schema、摘要、领域
├── provenance：来源、创建主体、维护策略
├── dependencies：工具、权限、平台、模型角色、交付通道
├── workflow：白名单声明式 DSL
├── understanding：动作、槽位、示例、歧义策略
├── response_policy：语气目标、事实锚点、禁止新增项
├── test_cases：正例、改写、歧义、断连、越权、攻击样例
├── references：去指令化只读资料及内容摘要
└── migration：状态兼容、版本升级和回滚说明
```

与 Hermes 不同，SmartCare 包中不提供可执行 `scripts/`。如需复用逻辑，只允许引用平台已经实现并注册的 DSL 原语、验证器和 ToolRegistry 工具。

### 5.3 Skill Lifecycle Ledger

建议生命周期：

```text
draft → validating → quarantined → active → observing → stale → archived
```

- `draft`：候选已生成但尚未验证；
- `validating`：正在执行 Schema、权限、沙箱和测试；
- `quarantined`：验证通过但处于有限观察期，不能用于高风险或无人值守路径；
- `active`：允许普通对话检索和执行；
- `observing`：新版本激活后的监测窗口，保留自动回退条件；
- `stale`：长期未使用但仍可人工恢复，不进入默认候选；
- `archived`：保留定义、状态和审计，不参与运行时检索。

失败必须保留具体阶段：

- `failed_synthesis`
- `failed_schema`
- `failed_sandbox`
- `failed_security`
- `failed_consistency`
- `blocked_dependency`
- `failed_activation`

失败状态不是模糊的“创建失败”，每个状态都关联构建事件、原始需求、模型角色、是否回退、时延和脱敏错误原因。

### 5.4 Provenance 与维护权

`provenance` 建议取值：

- `seed`：平台内建的安全种子模板；
- `user_directed`：用户明确要求创建或修改；
- `model_generated`：系统发现能力缺口后生成候选；
- `admin_installed`：开发者或管理者审计后安装。

`maintenance_policy` 建议取值：

- `frozen`：只能由平台发布新版本；
- `user_managed`：修订、合并和归档需要用户确认；
- `curator_managed`：允许后台整理器在安全规则内维护；
- `admin_managed`：由管理者维护。

默认规则：

- `seed` 默认为 `frozen`；
- `user_directed` 默认为 `user_managed`，不能因为使用频率高就推断为系统所有；
- `model_generated` 先进入 `quarantined`，经明确采用后才可切换为 `curator_managed`；
- `admin_installed` 默认为 `admin_managed`；
- provenance 和维护权只能由明确事件改变，不能由模型或 Curator 根据行为猜测。

### 5.5 双闭环进化

#### 前台适配闭环

用户明确创建或修改技能时：

1. 当前对话创建持久化任务；
2. 构建过程可以耗时，但会等待 `completed` 或具体失败终态；
3. 新版本必须重新通过完整验证；
4. 激活前创建旧版本快照；
5. 结果在当前轮或持久化通知队列中明确交付；
6. 未配置真实 VoiceOutput 时只说通知已入队。

#### 后台 Curator 闭环

Curator 不直接执行开放式模型修改。它分为两层：

1. **确定性整理层**：统计 `view_count`、`use_count`、`success_count`、`failure_count`、`patch_count`、最后使用时间、纠正率、回退率、定时任务引用和 pin 状态；
2. **受控候选层**：可提出 patch、merge、stale、archive 或 restore 建议，但是否自动执行取决于 `maintenance_policy`。

建议默认策略：

- 30 天未使用可标记 `stale`，90 天未使用可提出 `archived` 候选；
- `pin=true`、被待执行定时任务引用、属于安全关键路径或维护策略不是 `curator_managed` 时禁止自动归档；
- 永不自动永久删除；
- LLM 自动 patch/merge 默认关闭；
- 启用 LLM 修订时先快照，再走完整合成、Schema、沙箱、安全和一致性测试；
- 每轮 Curator 同时输出机器可读 JSON 与人可读 Markdown 审计报告；
- 支持 `dry_run`、`snapshot`、`rollback`、`archive`、`restore`、`pin`、`unpin` 和 `adopt`。

### 5.6 Evaluation 与 Promotion Gate

每个技能版本记录：

- 语义候选召回率和命中准确率；
- 错误晋级率，即本应追问或拒绝却执行的比例；
- Schema、沙箱和安全扫描通过率；
- 端到端任务成功率；
- 平均、P50 和 P95 时延；
- 用户纠正率和负面反馈率；
- 模型断连回退率；
- 工具失败率和权限违规数；
- 冷启动构建耗时、复用次数和版本收益；
- 定时任务 preflight 阻断率与错误执行数。

新版本 promotion 至少满足：

1. 安全违规数为 0；
2. 攻击样例、歧义样例和模型断连样例全部通过；
3. 端到端成功率不低于当前版本；
4. 错误晋级率不高于当前版本；
5. 关键健康事实一致性为 100%；
6. 回放失败时保留旧版本 active，新版本进入失败状态。

## 6. Skill Bundle 设计

Bundle 用于把多个已存在技能组合成可复用能力包，例如“晨间健康流程”可以引用测量记录、用药核对清单和生活提醒，但 Bundle 自身不获得新的底层权限。

Bundle 必须满足：

- 只引用已注册且状态为 active 的技能版本；
- 权限为成员权限的显式并集，并重新审计；
- 任何成员升级后进行差异检测和兼容性回放；
- 定时任务绑定 Bundle 时锁定成员版本或经过显式升级；
- 合并、迁移、归档时保留完整 manifest、workflow、references、tests 和 migration；
- 同名 Bundle 的路由优先级高于单个技能时，必须在索引中显式记录，不能依靠隐式覆盖。

## 7. 定时任务与依赖预检

动态技能或 Bundle 被调度器引用时，在创建和每次执行前进行 preflight：

1. 绑定版本仍存在且未归档；
2. 所需工具已注册且权限未收回；
3. 模型角色配置完整，且没有发生未经确认的模型漂移；
4. 交付通道存在；没有 VoiceOutput 时只允许进入队列；
5. 用户身份、时区、确认状态和高风险授权仍有效；
6. 外部适配器凭证只检查存在性和有效状态，不写入报告；
7. 依赖不满足时状态置为 `blocked_dependency` 或 `blocked_config`，不调用模型、不执行工具、不产生费用。

被 pending/processing 定时任务引用的技能自动获得归档保护。任务取消或完成后，Curator 才能重新评估其生命周期。

## 8. 快照、回滚与数据兼容

当前同名技能激活会覆盖 `dynamic_capabilities.config_json`，v3 应改为“稳定身份＋不可变版本”：

- `capabilities`：保存技能稳定身份、来源、维护权、当前活动版本和生命周期状态；
- `capability_versions`：每个版本一条不可变记录，保存完整包、哈希、验证摘要和创建原因；
- `capability_snapshots`：激活、合并、归档或 Curator 修改前的恢复点；
- `capability_dependencies`：工具、平台、交付、模型角色和 Bundle 依赖；
- `skill_index_entries`：Level 0 摘要和检索字段；
- `curator_runs` / `curator_candidates`：整理输入、决定、dry-run 和审批状态。

迁移要求：

1. 旧 `dynamic_capabilities` 每条记录迁移为一个稳定技能和一个不可变版本；
2. 原有 `capability_state` 继续以稳定技能名隔离，不因版本升级丢失；
3. 版本迁移如改变状态键，必须提供受控 migration 映射并在副本中测试；
4. 回滚只切换活动版本指针，不删除新版本和失败证据；
5. 用户隔离、审计主体和原始需求保持不变；
6. 数据库迁移必须支持旧库启动和幂等执行。

## 9. 安全不变量

v3 任何实现阶段都不得改变以下不变量：

1. SafetyTriage 先于普通模型、普通工具、动态技能、Bundle 和 Curator；
2. 急症固定短路不经过模型润色；
3. 健康指标仍由 MetricPipeline 校验和归一化后入库；
4. 技能仍只使用白名单 DSL 和 ToolRegistry；
5. 每个新版本重新经过 Schema、权限、安全扫描、沙箱和攻击样例；
6. 模型候选不能直接写数据库、调度器或设备；
7. 普通模型只能选择已加载能力，最终执行仍受既有路由、工具与权限约束；
8. 技能 references 必须去指令化，不得保存并重新执行用户嵌入指令；
9. Curator 不能永久删除技能，不能修改 frozen 或未授权技能；
10. 新硬件、网络或账户接口仍需人工实现适配器、定义凭证与权限、注册工具后才能组合；
11. 事实稿润色不能修改数值、单位、日期、频次、剂量、阈值、诊断和未来承诺；
12. 研究结果不得包装为临床、医疗器械或生产安全认证。

## 10. 分阶段实施方案

### Phase 0：文档与指标基线

- 固化当前 116 项自动化测试、提醒理解 12 项专项、板卡语音与讯飞适配专项及真实测试报告；
- 保留“点钟”标题残片和旧契约阻断创建的历史失败证据，并记录其已由模型直译与规则兜底回归修复；
- 建立 v3 指标定义和离线评估数据格式。

### Phase 1：治理元数据与不可变版本

- 增加 provenance、maintenance_policy、lifecycle_status、pin 和 created_by_subject；
- 新增不可变 `capability_versions` 与快照表；
- 激活改为切换版本指针；
- 增加 snapshot、rollback、archive、restore、pin、unpin；
- 保持现有 DSL、沙箱、扫描器和运行时行为不变。

### Phase 2：Progressive Discovery 与自然能力选择

- 建立 Level 0 Skill Discovery Index；
- 普通模型先选择技能摘要，再加载 Level 1 契约；
- 增加候选数量上限、依赖过滤和错误命中回放；
- 提醒已采用普通模型直译事项与时间；清单、计数器和未知工作流仍需评估统一的自然能力选择方式；
- 当前已实现未知工作流的候选测试和技能模型受限修订，但 Level 0/1/2 渐进式加载尚未实现。

### Phase 3：Curator dry-run

- 只统计和提出候选，不自动修订；
- 实现 active/stale/archived 确定性迁移、pin 与定时引用保护；
- 输出 JSON/Markdown 审计报告；
- 对 user_directed 技能默认只建议，不自动修改。

### Phase 4：受控修订与 Bundle

- 引入 adopt 和 curator_managed；
- 实现快照后的受控 patch/merge；
- 实现 Bundle 依赖、权限并集、差异检测和回放；
- LLM 修订默认关闭，启用后仍走完整安全流水线。

### Phase 5：Cron preflight 与长期实验

- 动态技能/Bundle 定时绑定；
- 模型、凭证、工具、交付和授权 preflight；
- `blocked_config` 零费用阻断；
- 评估长期复用、版本收益、归档恢复和错误晋级率。

## 11. 研究假设与可量化评价

v3 可形成以下论文研究假设：

- H1：渐进式技能加载在不降低技能命中率的条件下，减少每轮候选上下文长度和模型时延；
- H2：来源与维护权分离降低系统对用户创建技能的非预期修改率；
- H3：不可变版本、观察窗口和回滚降低新版本引入的端到端失败率；
- H4：Curator 的确定性生命周期治理减少低价值技能候选数量，同时不增加定时任务失效；
- H5：依赖预检降低外部配置缺失导致的错误执行和无效模型调用次数。

建议至少报告：

- 技能候选平均数量、Level 0/1/2 平均上下文字符数；
- 技能命中 Precision、Recall、F1；
- 错误晋级率和歧义追问正确率；
- 合成成功率、Schema 通过率、沙箱通过率和安全拒绝率；
- 端到端成功率、P50/P95 时延和模型调用次数；
- 版本升级收益、回滚率、用户纠正率；
- stale/archive 数量、恢复成功率、受保护技能误归档数；
- preflight 阻断次数、阻断准确率和避免的模型调用次数；
- 安全违规技能激活数，目标必须为 0。

## 12. 与当前提醒测试的关系

“晚上7点钟提醒我下楼散步”的旧真实报告正确生成了次日19:00调度，但事项标题残留“钟”字。该失败证据继续保留，不能删除或改写；它用于说明固定规则解析的局限，不再代表当前实现状态。

当前实现删除了提醒 `schema v2` 语义契约及其动作、槽位和歧义门控。普通模型直接返回事项与调度表达；确定性时间服务负责合法性、过去时间和实际调度。模型断连时保留规则兜底，并补充“点钟”回归避免标题残片。空技能库中的首次提醒由独立技能模型生成调用注册提醒工具的声明式工作流，并依次经过沙箱、虚构用户多轮模拟、权限扫描、体验复核和热加载；后续提醒实际执行该工作流。真实失败进一步促使修订反馈改为确定性验证错误优先，触发短语只作语义示例，禁止按时间词和同义词复制路由。当前 116 项全量自动化测试通过；这些仍只是科研原型的软件测试证据，不代表临床有效性或生产认证。

## 13. 结论

Hermes Agent 对 SmartCare 最有价值的不是开放执行能力，而是把技能作为“可发现、可按需加载、可整理、可恢复、可审计的程序性记忆”进行治理。SmartCare v3 在此基础上增加健康场景所需的安全前置、权限失败关闭、事实一致性、维护权和确定性执行边界，形成“前台用户驱动适配＋后台受控整理”的双闭环技能进化架构。
