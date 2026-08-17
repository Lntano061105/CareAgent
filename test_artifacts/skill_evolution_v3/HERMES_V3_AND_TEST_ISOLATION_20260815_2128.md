# Hermes启发的技能进化v3与离线测试隔离报告

- 时间：2026-08-15 21:28:19（UTC+08:00）
- 本地项目：`D:\Personal\SmartCareRobot_Suanneng`
- BM1684项目：`/home/linaro/SmartCareRobot_Suanneng`
- 数据说明：单元测试使用临时SQLite数据库和虚构输入；报告不包含任何密钥值。

## 1. 本轮设计产物

新增 `docs/HERMES_INSPIRED_SKILL_EVOLUTION_V3.md`，把 Hermes Agent 可迁移的渐进式技能加载、技能包、Curator、快照回滚和Cron preflight，改造为 SmartCare 的受约束技能治理方案。

设计继续保留：SafetyTriage前置、白名单DSL、ToolRegistry、健康读写权限、每版Schema/沙箱/安全扫描、事实一致性保护、失败关闭和通知队列边界。设计明确拒绝任意Python、Shell、文件操作、模型生成URL和自动获得设备或账户权限。

同步更新：

- `README.md`
- `docs/ARCHITECTURE.md`
- `docs/CAPABILITY_EVOLUTION.md`
- `docs/SKILL_CREATION_V2.md`
- `docs/SMARTCARE_ACADEMIC_FRAMEWORK_REPORT.html`
- `docs/figures/smartcare_framework_academic.svg`

## 2. 首次BM1684回归失败

在BM1684保留完整 `.env` 配置的条件下运行43项单元测试，结果为40项通过、3项失败，耗时81.108秒。

失败用例：

1. `test_agent_detects_capability_gap_and_attempts_background_creation`
2. `test_generated_workflow_with_code_is_rejected_by_security_scan`
3. `test_unknown_task_builds_sandboxed_workflow_hot_loads_and_revises`

三个失败的共同原因不是业务代码逻辑变化，而是测试隔离失效：测试显式传入了普通桩模型，但 `create_default_agent()` 仍根据 `.env` 创建并覆盖独立技能模型，因此本应返回固定JSON或固定错误的构建任务实际访问了外部技能模型。

从返回内容可以确认至少三个技能合成用例收到了外部模型响应。按测试触发点计为3个技能构建请求；底层网络重试次数没有单独计量。本轮不是压力测试，没有循环扩大请求次数。

## 3. 最小修复

`create_default_agent()` 新增可选 `skill_model` 依赖注入参数：

- 显式传入时，优先使用调用者提供的技能模型；
- 未显式传入时，生产运行仍按 `.env` 选择独立技能模型；
- 专用配置不完整时仍回退普通模型。

单元测试同时显式注入普通测试模型和技能测试模型，避免配置完整的测试机把固定桩替换为真实模型。该修改不改变生产默认模型选择，也不改变技能DSL、权限、安全扫描或沙箱边界。

## 4. 修复后验证

### 本地

- 动态技能相关测试：12/12通过，4.578秒；
- 全量离线测试：43/43通过，7.859秒。

### BM1684

- `.env` 保持存在且配置不清空；
- 全量离线测试：43/43通过，10.362秒；
- 成功回归中的技能合成用例使用显式桩模型，没有调用真实独立技能模型；
- `test_model_gateway` 中的HTTP错误与重试测试使用本地测试替身，不是外部API压力测试。

## 5. 模型使用结论

| 阶段 | 普通模型 | 独立技能模型 | 结论 |
|---|---|---|---|
| 首次BM1684回归 | 测试桩 | 至少3个构建用例误用了已配置外部模型 | 失败，暴露测试隔离缺陷 |
| 修复后本地回归 | 测试桩 | 测试桩 | 43/43通过 |
| 修复后BM1684回归 | 测试桩 | 测试桩 | 43/43通过，无真实模型调用 |

## 6. 剩余限制

- Hermes启发的v3生命周期治理目前是设计方案，尚未实现不可变版本、Curator、Bundle和依赖preflight；
- 当前同名技能激活仍覆盖旧配置，不能可靠回滚；
- 定时任务真实测试中的“点钟”事项标题残留仍未修复；
- 首次失败回归的底层模型网络重试次数未单独记录，只能确认3个测试构建路径收到了外部响应。
