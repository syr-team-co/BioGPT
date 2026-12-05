# Runtime Engine 架构

## 定位

Runtime Engine 管理“可被创建、探测、停止和替换的执行资源”。第一版以 Docker Specialist 为真实后端，但领域模型不把 Runtime 等同于 Docker；后续可接入本机进程、远程沙箱、Python/R Kernel 或云端执行器。

它与其他核心模块的边界是：

- Gateway 接收并标准化消息；Binding Engine 决定消息属于哪个 Specialist。
- Specialist System 保存稳定的 Profile 与项目级 Specialist 身份。
- Session Engine 保存长期逻辑会话、Checkpoint 和当前 RuntimeHandle。
- Runtime Engine 管理短寿命执行资源及其代际、健康和生命周期。
- Observer Engine 接收 Runtime 事实，形成可重放投影与 Resume Pack。

```text
Gateway -> Binding -> Specialist System
                            |
                            v
                     Runtime Engine
                    /      |       \
          Runtime ledger  Session  Observer
                |          Handle    facts
                v
       Legacy Docker Backend
                |
       ContainerManager / Docker
```

## 领域身份

- `specialist_instance_id`：稳定的项目成员身份，容器重建后不变。
- `session_id`：稳定的逻辑工作会话，Runtime 停止后仍存在。
- `runtime_id`：单次执行资源身份，由项目、Session、Specialist 和代际确定。
- `generation`：同一 Specialist Session 每次创建新 Runtime 时递增。
- `runtime_version`：每次 Runtime 状态写入递增，用于乐观并发控制。
- Session 中的 `runtime_generation` 独立递增，用于防止旧 Runtime 解绑新 Runtime。

## 生命周期

```text
starting -> running -> degraded -> running
    |          |           |
    |          +-----------+-> stopping -> stopped
    |          |           |
    +----------+-----------+-> failed
               |
               +--------------> orphaned -> stopping -> stopped
```

主要流程：

1. 启动前确保 Project Session 和 Specialist Session 存在。
2. 先写入 `runtime.starting`，再调用真实 Docker 后端。
3. 容器成功后写入 `runtime.running`，随后把 RuntimeHandle 附着到 Session。
4. 附着成功写入 `runtime.session_attached`；附着失败则 Runtime 进入 `degraded`，不会伪装成完整成功。
5. 停止时依次写入 `stopping`、调用 Docker、写入 `stopped`、解绑 Session，再写入 `session_detached`。
6. 探测发现资源消失时 Runtime 进入 `orphaned`，并且只在自己仍是当前 RuntimeHandle 时解绑 Session。
7. 旧版本发起的停止请求返回 409，不会触碰真实容器。

## 持久化

每个项目拥有独立账本：

```text
<project>/.biolab/runtime_engine/
  events.jsonl       # append-only Runtime 事实
  state.json         # 可从账本重建的投影
  .write.lock        # 跨线程、跨进程写锁
```

事件先追加并 `fsync`，投影再原子替换。`state.json` 丢失、落后或与账本尾部不一致时，会从 `events.jsonl` 自动重放。幂等键绑定到同一 Runtime，禁止跨 Runtime 复用。

## Docker 适配层

第一版没有重写成熟的容器能力，而是通过 `LegacyDockerRuntimeBackend` 复用：

- `ContainerManager` 的镜像选择、卷挂载、资源限制、命令执行和容器清理；
- `LegacyWorkerRuntimeAdapter` 对 Specialist 实例状态的兼容更新；
- Specialist 原有 start/stop API 和 WorkerRuntime 的 Specialist 分支。

因此旧调用者仍调用 Specialist System，但实际生命周期已经自动进入 Runtime Engine。底层适配器可替换，Runtime、Session 和 Observer 的上层协议不需要改变。

## Observer 与恢复

Runtime Engine 向 Observer 写入 `runtime.*` 事件。Observer 投影保存：

- Runtime 状态、代际、版本、健康和容器快照；
- Specialist 当前或最近 Runtime；
- Runtime 对应 Session 以及同步状态。

Resume Pack 包含有限数量的最新 Runtime，Project Recovery 的 continuation context 也携带这些快照。因此系统重启后不依赖聊天历史猜测“哪个容器属于哪个 Specialist”。

## API

- `GET /api/runtime/runtimes`：列出项目 Runtime。
- `GET /api/runtime/runtimes/<id>`：读取单个 Runtime。
- `POST /api/runtime/specialists/<instance_id>/start`：启动或复用 Specialist Runtime。
- `POST /api/runtime/runtimes/<id>/probe`：刷新真实资源健康状态。
- `POST /api/runtime/runtimes/<id>/stop`：携带 `expected_runtime_version` 安全停止。
- `GET /api/runtime/runtimes/<id>/events`：读取 Runtime 审计事件。

命令执行仅作为后端内部接口存在，没有开放通用 HTTP shell API。账本只记录命令 SHA-256、退出码和完成时间，不保存命令正文，避免把敏感参数复制到长期审计数据。

## 代码边界

- `backend/services/runtime/domain.py`：状态、转换和领域错误。
- `backend/services/runtime/project_runtime_store.py`：账本、投影、锁和重放。
- `backend/services/runtime/runtime_engine.py`：生命周期、Session 同步和 Observer 事实。
- `backend/services/runtime/legacy_docker_backend.py`：现有 Docker 能力适配器。
- `backend/services/runtime/specialist_runtime_bridge.py`：Specialist System 兼容桥。
- `backend/routes/runtime_routes.py`：只暴露受控生命周期 API。
- `scripts/verify_runtime_engine.py`：真实 Docker、后端重启、Session 和 Observer 联合验收。

## 后续阶段

- 启动中断后的自动协调：区分“账本已写、容器未建”和“容器已建、Session 未附着”。
- 后台健康探测与退避策略，而不是只在用户操作时探测。
- CPU、内存、磁盘和运行时配额策略。
- Runtime Backend 插件协议，以及进程、Kernel、远程沙箱适配器。
- 受 Session/Task 授权约束的命令调度队列和流式输出通道。
