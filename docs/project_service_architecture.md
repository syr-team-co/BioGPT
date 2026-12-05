# Project Service 与 Project Workspace V2

## 1. 定位

Project 是平台的顶层服务场景，不是提示词集合，也不是新的执行引擎。Project Service 负责把长期复杂项目的稳定身份、业务定义和各引擎的真实状态聚合成一个产品入口。

Project Service 不复制执行状态。权威数据边界如下：

- Project Service：项目名称、描述、服务场景、Domain Pack、标签、成员与角色。
- Observer Engine：项目目标、约束、任务提案、任务状态、决策、成果索引、风险和时间线。
- Specialist System：项目内 Specialist 实例。
- Session Engine：可恢复的逻辑执行会话。
- Runtime Engine：可替换的 Docker/执行资源。
- Gateway/Binding Engine：消息标准化、会话及 Specialist 路由。

```mermaid
flowchart TD
    UI[Project Workspace V2] --> PS[Project Service]
    PS --> PM[(Project Metadata)]
    PS --> OE[Observer Engine]
    PS --> SS[Specialist System]
    PS --> SE[Session Engine]
    PS --> RE[Runtime Engine]
    OE --> EL[(Append-only Event Ledger)]
    UI --> LAB[Project Lab / BioLab Domain Pack]
```

## 2. 持久化

每个项目的元数据保存于：

```text
<project>/.biolab/project_service/project.json
```

文件采用原子替换写入，包含 `metadata_version` 乐观并发版本。项目的稳定 `project_id` 继续由 Gateway 的 Project Binding Store 产生，避免出现第二套项目身份。

项目目标没有写入该文件，而是通过 `project.objective.updated` / `project.objective.confirmed` 事件进入 Observer 账本。这样目标变化、确认人和时间都能够被恢复和审计。

## 3. Workspace 聚合模型

`GET /api/projects/workspace` 返回 `syrbiogpt.project.workspace.v2`，包含：

- `project`：项目定义、目标、进度和 Observer revision。
- `needs_your_decision`：等待用户确认的 Task Proposal。
- `in_progress`：ready、queued、running、blocked 的工作。
- `recent_outcomes` / `execution_records`：终态任务及其关联成果。
- `timeline`：Observer 事件的倒序视图。
- `health`：Observer 的确定性项目健康摘要。
- `resources`：Specialist、Session、Runtime、Artifact 的项目级数量和记录。
- `authority`：每类字段的权威维护者，明确 `duplicated_execution_state=false`。

## 4. 用户确认闭环

任务确认卡不是独立状态库，而是 Observer Task Proposal 的产品视图：

1. 系统或 Specialist 产生 `task.proposed`。
2. 需要确认时，Observer 状态为 `awaiting_confirmation`。
3. Project Workspace 展示目标、预期产出以及 Confirm/Decline。
4. Confirm 产生 `task.confirmed`，任务进入 `ready`。
5. Decline 产生 `task.cancelled`，仍保留在时间线和 Execution Record 中。
6. 两个动作都携带 `expected_task_version`，过期页面不能覆盖较新的决策。

## 5. API

```text
GET   /api/projects/current
PATCH /api/projects/current
GET   /api/projects/workspace
POST  /api/projects/tasks/<task_id>/confirm
POST  /api/projects/tasks/<task_id>/decline
POST  /api/projects/decisions
```

兼容策略：Project Workspace V2 默认展示产品化首页；`Open Project Lab` 仍可进入成熟的 BioLab Domain Pack 工作台。旧执行能力没有被删除，后续可逐项从兼容工作台迁移为通用 Project 能力。

## 6. 当前完成范围与后续

V2 已完成项目定义、跨引擎只读聚合、任务确认闭环、成果/时间线/资源总览，以及 BioLab 兼容入口。

后续仍需：

1. 将成员角色接入真实认证与 RBAC，而不仅是项目元数据。
2. 支持项目列表、归档、模板和跨机器迁移。
3. 将 Execution Record 扩展为稳定独立契约，并补齐 Provenance/Evidence。
4. 将 BioLab 进一步收敛为可安装 Domain Pack，并验证第二个非生信领域包。
