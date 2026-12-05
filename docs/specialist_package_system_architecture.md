# Specialist Package System 架构与实现基线

## 1. 定位

Specialist Package System 管理一个项目 Specialist 的“期望依赖、精确依赖证据、不可变环境版本和当前版本绑定”。它不替代 Docker、pip、conda、R、apt 等安装器，也不拥有 Runtime 的运行状态。

核心区分：

- Package Manifest 表达用户希望直接依赖什么，是可编辑、带修订号的意图。
- Package Lock 表达某个环境实际解析出的精确版本，是不可变证据。
- Environment Version 把 Manifest、Lock、父版本和 Docker 镜像引用绑定为内容寻址的 `env_<hash>` 对象。
- Project Specialist Instance 保存当前 Environment Version 绑定；升级和回滚只改变绑定，不修改历史版本。
- `environment_version_id` 暂时保留为旧 Docker 镜像引用，保证成熟 Runtime 链路兼容；`package_environment_version_id` 是新的规范环境身份。

```mermaid
flowchart LR
    UI[Specialist Studio] --> M[Package Manifest + revision]
    RT[Runtime package observations] --> L[Exact Package Lock]
    M --> EV[Immutable Environment Version]
    L --> EV
    IMG[Docker image reference] --> EV
    PARENT[Parent env version] --> EV
    EV --> B[Instance binding + binding version]
    B --> RA[Runtime Adapter]
    RA --> D[One Specialist / one Docker]
    B --> H[Append-only binding history]
```

## 2. 持久化边界

每个项目在自己的控制目录中保存包系统数据：

```text
<project>/.biolab/specialists/package_system/
├─ instances/<instance_id>/
│  ├─ package-manifest.json
│  └─ binding-history.json
└─ environments/<env_id>/
   ├─ environment.json
   ├─ package-manifest.json
   └─ package-lock.json
```

Manifest 采用原子替换写入，并以 `expected_revision` 做乐观并发控制。Environment 目录只创建一次；环境 ID 由 instance、profile、父版本、镜像引用、Manifest digest 和 Lock digest 计算，已创建内容不得原地更新。

Project Specialist Instance 新增：

- `package_environment_version_id`：当前规范环境版本。
- `environment_binding_version`：每次激活或回滚递增，用于拒绝过期界面操作。
- `environment_version_id`：由当前环境的 `image_ref` 同步，继续服务旧 Docker Runtime Adapter。

## 3. 生命周期

### 3.1 Manifest

Specialist Studio 读取实例当前 Manifest。尚未创建 Manifest 的旧实例会从实例自己的运行时包账本生成 revision 0 默认视图，不会读取或污染其他实例。保存时 revision 加一；重复包名按 ecosystem + name 去重。

### 3.2 Lock 与环境创建

创建环境版本时，系统读取 Manifest，并用以下证据产生 Lock：

1. 本次镜像晋升显式报告的精确安装版本。
2. 当前 Specialist Instance 独立包账本中观测到的精确版本。
3. Manifest 中无法找到精确已安装版本的直接依赖会阻止版本创建。

Lock 同时保留 Manifest 直接依赖和已观测到的精确传递依赖。空 Manifest 可以创建空 Lock，用于无额外包的基础镜像版本。

### 3.3 升级

新的镜像快照或运行时依赖晋升调用同一 Package System 服务：创建以当前环境为 parent 的新 `env_<hash>`，随后原子绑定到实例。Worker/Profile 的稳定身份、项目工作区和历史环境不变。

### 3.4 回滚

回滚不创建或改写环境，而是验证目标 Environment 属于当前实例，再以 `expected_binding_version` 切换绑定。绑定历史记录旧版本、新版本、动作、操作者和时间。Runtime 停止后再次启动时使用目标环境携带的镜像引用。

## 4. API

```text
GET  /api/specialist/instances/<instance_id>/packages
PUT  /api/specialist/instances/<instance_id>/packages/manifest
POST /api/specialist/instances/<instance_id>/environments
POST /api/specialist/instances/<instance_id>/environments/<env_id>/activate
```

所有 API 都要求 `project_path`，并验证实例和环境的项目归属。Manifest 修订冲突与环境绑定冲突返回 HTTP 409；未知实例或环境返回 404；缺少精确版本等契约错误返回 400。

## 5. 与现有系统的关系

- Specialist System 拥有 Manifest、Lock、Environment Version 和实例绑定。
- Runtime Engine 读取绑定后的镜像引用并管理真实容器，不修改包版本历史。
- Observer Engine 后续可以观察环境创建、升级和回滚事实，但不拥有版本注册表，也不能自行批准升级。
- Project Service 只聚合 Specialist 实例，不复制 Package System 状态。
- Legacy Worker Package/Profile Builder 保留为兼容入口；新的项目包主入口是 Specialist Studio 的 Package environments 页面。

## 6. 当前验收不变量

- 同一个实例的环境 ID 是内容寻址且不可变的。
- Lock 中每个包都有精确版本；未知直接依赖不能伪装成已锁定环境。
- 升级产生 parent 链；回滚不删除或覆盖新版本。
- 过期 Manifest 和绑定写入被乐观版本拒绝。
- 旧实例文件可以继续读取；新绑定继续为旧 Runtime 同步 Docker image ref。
- 不同 Project Specialist Instance 的 Manifest、包账本、环境和历史相互隔离。
- Docker 镜像保存与 runtime-dependency image promotion 都优先进入规范环境版本链。

## 7. 后续边界

当前版本完成本地 Manifest/Lock、不可变 Environment Version、显式激活/回滚、镜像晋升接入和产品界面。后续工作属于增强，而不是当前闭环缺口：接入真实依赖解析器的完整 transitive SBOM、镜像 digest 与签名、构建健康检查、跨机器 Registry、Evaluator 和人工 Promotion Gate。
