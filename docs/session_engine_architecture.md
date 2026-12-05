# Session Engine 架构

## 定位

Session Engine 管理“长期存在的逻辑会话”，Runtime Engine 管理“可以被销毁和替换的执行环境”。

- `SessionRecord` 是稳定身份，保存项目上下文、生命周期、当前 Checkpoint 和 Runtime 引用。
- `RuntimeHandle` 只是附着在 Session 上的可替换句柄；Docker、进程或执行内核重建时，Session 身份不变，`runtime_generation` 递增。
- Observer 提供可验证的项目事实和 Resume Pack；Session Engine 决定从哪个 Checkpoint 继续；Gateway/Binding 决定把已确认的命令发给哪个 Specialist；Runtime 执行命令。

```text
User / UI
   |
   v
Gateway -> Binding -> Specialist
   |                     |
   |                     v
   |                Runtime Engine
   |                     |
   v                     v
Session Engine <---- RuntimeHandle
   |
   +-- SessionRecord
   +-- immutable Checkpoints
   +-- lifecycle / optimistic version
   +-- recovery authorization
   |
   v
Observer Resume Pack / project facts
```

## 生命周期

Session 状态：

```text
active
  -> suspended
  -> awaiting_confirmation
  -> completed / failed / closed

suspended
  -> active / awaiting_confirmation / recovering / failed / closed

awaiting_confirmation
  -> recovering / suspended / active / closed

recovering
  -> active / suspended / completed / failed / closed
```

每次写操作都要求 `expected_session_version`，成功后版本加一。过期卡片或并发写入返回 `409`，不会覆盖新状态。

## 持久化

每个项目写入：

```text
<project>/.biolab/session_engine/
  events.jsonl       # append-only 事实账本
  state.json         # 可重建投影
  .write.lock        # 跨线程、跨进程写锁
```

特性：

- 事件先 `fsync`，投影再原子替换。
- `state.json` 丢失或落后时自动从 `events.jsonl` 重建。
- Checkpoint 作为不可变事件保存，Session 只移动 `active_checkpoint_id` 指针。
- 幂等键绑定到 Session，不能跨 Session 复用。
- Linux 使用 `fcntl`，Windows 使用 `msvcrt`，并保留进程内 `RLock`。

## Project Recovery 接入

1. Observer 生成 Resume Pack 和证据摘要。
2. Session Engine 确保 Project Session 存在，冻结一份 recovery Checkpoint。
3. UI 显示待确认恢复卡，同时携带 Observer revision、Task version、Binding snapshot、Execution checkpoint 和 Session version。
4. 用户确认时重新核对所有版本；任一事实变化都拒绝旧卡片。
5. Session 进入 `recovering`，Gateway/Binding 执行路由。
6. 成功后 Session 回到 `active` 并附着新 `RuntimeHandle`；失败后进入 `suspended` 并保留错误和 Checkpoint。

原接口 `/api/session/project/resume` 与 `/api/session/project/resume/confirm` 保留，返回值新增 `session` 和 `session_checkpoint`。

## API

- `GET|POST /api/session/project`：取得或初始化项目逻辑 Session。
- `GET|POST /api/session/sessions`：列出或创建 project/specialist/chat Session。
- `GET /api/session/sessions/<id>`：读取 Session。
- `POST /api/session/sessions/<id>/transition`：带版本保护的生命周期变更。
- `GET|POST /api/session/sessions/<id>/checkpoints`：列出或创建 Checkpoint。
- `GET /api/session/sessions/<id>/events`：读取单个 Session 的审计事件。

Runtime 的附着和分离目前是后端内部接口 `attach_runtime()` / `detach_runtime()`，不向普通用户暴露直接操作 Docker 的 API。

## 代码边界

- `backend/services/session/domain.py`：状态、转换规则和领域错误。
- `backend/services/session/project_session_store.py`：账本、投影、锁和重放。
- `backend/services/session/session_engine.py`：Session/Checkpoint/RuntimeHandle 领域操作。
- `backend/services/session/project_recovery_service.py`：Observer Resume Pack 与 Gateway dispatch 的协调适配层。
- `backend/routes/session_routes.py`：HTTP API。
- `scripts/verify_session_engine.py`：Docker 重启、Runtime 中断和投影重建验收脚本。

## 暂不属于 Session Engine

- Docker 创建、停止、资源配额和健康检查。
- Python/R kernel、进程执行、stdout/stderr 流。
- Specialist 的选择和聊天框绑定。
- Observer 的事实归纳、风险判断和项目摘要。

这些能力分别留在 Runtime、Binding/Gateway 和 Observer 中，防止 Session Engine 重新变成一个大而全的 BioLab 服务。
