# SmartCare Agent 实时测试与进化观测台

## 1. 用途

该页面用于在真实测试过程中观察 SmartCare Agent，而不是展示静态架构图。测试人员可以直接提交多轮文本对话，并同时查看安全筛查、意图、工具证据、回答、记忆、Episode、能力构建、策略进化、调度和通知状态。

页面复用现有 `CareAgent`、`HealthRepository` 和动态能力模块，不建立第二套智能体逻辑。所有对话仍遵守 SafetyTriage 优先、健康数值校验、工具权限、声明式 DSL、沙箱和安全扫描边界。

## 2. 启动方式

### 2.1 正式模型配置模式

```bash
cd /home/linaro/SmartCareRobot_Suanneng
export PYTHONPATH=src
~/.local/bin/uv run --python 3.12 python -m smartcare_agent.dashboard \
  --db data/dashboard_live.db \
  --host 127.0.0.1 \
  --port 8765
```

服务启动本身不会调用外部模型。只有通过页面提交对话后，普通模型或独立技能模型才可能按当前任务发生调用。

### 2.2 完全空白启动模式

需要重复展示“从零记忆、零技能开始”的完整过程时，运行：

```bash
cd /home/linaro/SmartCareRobot_Suanneng
SMARTCARE_DEMO_RELAXED_SKILL_REVIEW=1 bash scripts/start_fresh_dashboard.sh
```

脚本会在每次启动前完整备份 `data/dashboard_live.db`，然后清空25张运行数据表，包括会话、分层记忆、健康记录、提醒、通知及分通道交付记录、技能、调度、运行、Episode和策略进化记录。数据库表结构、程序文件和 `.env` 不受影响。备份写入 `test_artifacts/full_reset_backup/`。

这是测试环境专用的显式破坏性模式。核心 Dashboard 命令不会隐式清空数据库；直接使用 `--fresh-start` 时必须同时提供 `--confirm-fresh-start DELETE_ALL_SMARTCARE_DATA`。开始清理前应先确认没有仍在处理的页面交互或能力任务，并正常停止旧服务。

### 2.3 BM1684 每次重启零技能模式

当前板卡测试服务使用：

```bash
bash scripts/run_iflytek_dashboard_container.sh
```

该包装脚本默认向 Dashboard 显式传入 `--clear-skills-on-start --confirm-clear-skills DELETE_ALL_SMARTCARE_SKILLS`。服务创建 `CareAgent` 前会事务性清空动态技能、技能构建记录、技能使用与状态、提醒记录、待执行调度和技能/提醒通知；普通会话、健康档案、长期记忆、健康指标、Episode、策略数据和普通关怀通知继续保留。这样“5分钟后提醒我下楼散步”在每次重启后都必须重新进入提醒能力创建流程，不能复用上次激活的 `active_health_reminder`。

这一默认行为只位于 BM1684 测试启动脚本，不改变核心 Agent 的持久化语义。未来需要长期保留技能时，可在启动脚本前设置 `SMARTCARE_CLEAR_SKILLS_ON_START=false`。直接调用 Dashboard 参数时仍要求固定确认词，避免误清。

### 2.4 离线界面验证模式

```bash
export PYTHONPATH=src
~/.local/bin/uv run --python 3.12 python -m smartcare_agent.dashboard \
  --db data/dashboard_offline.db \
  --host 127.0.0.1 \
  --port 8765 \
  --offline
```

`--offline` 同时为普通模型和技能模型注入 `NullTextModel`。该模式适合验证页面、数据库、确定性工具和安全短路，不代表真实模型质量已经验证。

### 2.5 通过 SSH 隧道访问

在本机执行：

```powershell
ssh -L 8876:127.0.0.1:8765 linaro@192.168.31.100
```

然后访问：

```text
http://127.0.0.1:8876/
```

默认不建议直接监听 `0.0.0.0`。当前页面没有生产级身份认证；如需在局域网直接开放，应先补充身份、授权、审计主体和访问控制。

## 3. 异步测试机制

1. 浏览器向 `POST /api/chat` 提交虚构测试文本、`user_id` 和可选 `session_id`。
2. 固定 SafetyTriage 先检查输入；普通请求立即返回 HTTP 202、交互编号和简短受理回应，急症请求立即返回未经模型润色的急救提示。
3. 页面先显示用户原话和“已先回应”气泡，不等待技能模型完成。
4. 后台工作线程调用现有 `CareAgent.run()`；当确认需要新技能时，通过进度回调把受理话术更新为“正在准备能力，成功或失败都会告诉您”。
5. 页面每秒读取 `GET /api/state`，展示当前交互状态和 SQLite 中持续增加的能力构建事件。
6. 任务成功或失败后，临时受理气泡由持久化的最终回答替换，并显示真实终态、错误类型、工具证据、Episode 和调度结果。
7. 后台通知进入同一状态快照并作为主动文本消息插入对话区；页面实际渲染后调用 `POST /api/notifications/{id}/displayed`，只确认当前用户的 `text` 通道，不修改或伪造 `voice` 状态。

后台使用单工作线程串行执行页面请求，避免同一测试数据库中的多轮交互相互穿插。长时任务期间页面可以刷新，但下一轮请求会等待当前任务结束。

## 4. 页面与事实来源

| 页面区域 | 主要事实来源 |
|---|---|
| 测试对话 | `sessions`、`messages`，以及已发布的主动文本通知 |
| 当前交互状态 | 页面异步任务记录和 `AgentResult` |
| SafetyTriage、意图和时延 | `agent_runs`、当前交互结果 |
| 工具证据 | `tool_calls` |
| 健康与长期记忆 | `health_profile`、`health_facts`、`health_measurements`、`medications`、`reminders` |
| Episode | `agent_episodes`、`episode_evaluations` |
| 能力构建 | `capability_jobs`、`capability_build_events` |
| 活动技能与使用反馈 | `dynamic_capabilities`、`capability_usage` |
| 调度与通知 | `scheduled_events`、`notifications`、`notification_deliveries` |
| 策略进化 | `strategy_candidates`、`replay_results`、`strategy_versions` |

能力配置不会完整返回浏览器。页面只显示标题、描述、动作、权限、版本和测试数量等受控摘要。响应会递归脱敏 `api_key`、`secret`、`password`、`authorization` 和 `access_token` 字段。

## 5. 模型状态的解释

页面区分以下状态：

- 普通模型配置是否完整，以及普通模型思考模式关闭；
- 独立技能模型配置是否完整、是否独立于普通模型，以及技能模型思考模式开启；
- 独立技能模型缺失时是否回退普通模型；
- `--offline` 是否显式禁止真实模型调用。

“模型名称已配置”不等于“本轮真实调用成功”。真实技能模型调用、返回、JSON解析、审查和重试状态应以当前能力构建事件为准。

## 6. 专家演示建议

建议使用单独的虚构测试用户，并按以下顺序展示：

1. 提交健康指标记录，查看 MetricPipeline 后的结构化工具证据、健康记忆和 Episode。
2. 提交健康历史查询，展示记忆读取、确定性事实稿和回答一致性保护。
3. 提交急症文本，展示 SafetyTriage 固定短路且无普通工具调用。
4. 在空技能测试数据库中提交未知任务，切换到“进化层”观察候选、模型审查、沙箱、安全扫描、热加载和最终通知。
5. 查看调度事件和通知，明确区分“已触发”“页面已显示”和“真实机器人已经发声”。
6. 查看“评估与审计”，说明失败阶段不会被泛化，且模型配置状态不等同于真实调用结论。

## 7. 当前限制

- 页面提供文本输入和主动文本通知输出，不包含真实 ASR、TTS 或扬声器控制；`text=delivered` 不能解释为语音已播报。
- 当前没有生产级登录、角色权限和高风险操作确认模型。
- 页面内存中的交互队列在服务重启后不恢复，但对话、运行、Episode、能力任务和调度数据保存在 SQLite。
- 页面不提供技能删除、版本回滚、放宽安全扫描、外部设备控制或密钥管理功能。
- 页面观测的是通过该数据库运行的测试；其他进程使用不同数据库时，不会自动汇聚。
- 当前活动技能版本仍非不可变版本历史，页面会如实标记该边界未实现。
