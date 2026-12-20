# BioGPT 一键部署与启动

本公开源码仓库从独立快照开始，不包含旧仓库的开发历史、私密配置、运行数据、
数据库或 Specialist 镜像。请在新部署中配置自己的模型连接及运行环境。
非商业研究使用和修改须遵守根目录 LICENSE；商业使用须事先取得书面许可。

## 桌面预发布版（仅供测试）

[Windows 和 macOS 安装包及 SHA-256](https://github.com/syr-team-co/BioGPT/releases/tag/v0.1.2-desktop.1)。两个安装包均未正式签名，macOS 包未经 Apple 公证和 Mac 真机验证，Windows 全新电脑的完整安装流程也尚未验证。若系统拦截，请勿绕过安全提示，可参考下方源码部署方式。

**Windows 图形安装版（测试包）**：有 `BioGPT-Setup.exe` 的用户可直接双击安装，
之后通过桌面的 **BioGPT** 图标启动。首次部署需要网络；已在运行的旧部署可只关联快捷方式。
请参阅 [Windows 安装与打包说明](packaging/windows/README.md)。下文为源码部署流程。

**macOS 图形安装版（测试包）**：解压 `BioGPT-macOS.zip`，打开 `BioGPT.app`。
安装器单独适配 Apple 芯片和 Intel，并保留 Docker Desktop。首次使用需要联网并确认 Docker 条款。
详见 [Mac 安装与验证](packaging/macos/README.md)。这与下方直接从源码运行的 Dockerfile 不同。

## 前提

- 已安装并启动 Docker Engine / Docker Desktop，使用 Linux containers，且有 Docker Compose。
- 当前后端集成的 Codex / Claude 官方 CLI 为 Linux x86_64；推荐 Linux x86_64 或 Windows + WSL2/Docker。
  Apple Silicon/其他 ARM 主机需要另行配置并验证 amd64 模拟，不能视为已测试原生支持。
- 能访问 Docker 镜像源、系统/Python/npm 依赖源及所选模型服务；网络受限时先配置 Docker daemon 的代理。
- 不需要在宿主机安装 Python、Node、R、Conda、PostgreSQL 或 Redis。
- 代码放在固定目录，后续在同一目录启动。不要通过换目录名/Compose project name 来“升级”已有数据库。

## 首次部署：一条命令

获取代码后，在仓库根目录执行。

Linux / WSL：

```bash
bash deploy.sh
```

Windows PowerShell（Docker Desktop）：

```powershell
.\deploy.ps1
```

若本机策略不允许运行已下载的脚本，可对本次进程使用：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\deploy.ps1
```

只有 WSL 内安装了 Docker 的 Windows 用户，应在该 WSL 发行版内执行 Bash 入口。
`install.sh` / `install.ps1` 现在也是完整部署入口，不再只创建目录。
首次构建需要下载依赖，可能较慢；失败时原配置/数据保留，修正网络或配置后可重新执行。

部署会依次执行：

1. 检查 Docker daemon 和 Compose 的健康等待能力。
2. 用临时官方 Python 容器初始化配置；不需要宿主机 Python，初始化容器禁用网络。
3. 仅在缺失时创建 `.env` 和 `instance/mapcore/deploy.env`，生成随机数据库密码。
4. 检查当前实例是否有活动/暂停任务或聊天；检查失败也停止，不擅自终止任务。
5. 构建后端、前端和 Worker 基础镜像。Runner 与 Backend 使用同一应用镜像。
6. 等待 PostgreSQL、Redis 健康；显式初始化并核验 MapCore 表结构，未知版本拒绝自动升级。
7. 启动 Backend、独立 Runner、Frontend，等待全部健康后才报告成功。
8. Windows/WSL 复用已有文件通知桥，避免 NTFS 文件变化漏报。

已有 `.env`、模型设置/密钥、项目结果和 Specialist 快照不覆盖，不执行 `down -v`、
`prune`、自动删除孤立容器或旧项目自动迁移。新建私密配置在 Linux 上使用 0600 权限；
Windows/NTFS 上还应通过宿主机账号/ACL 保护仓库和 `instance/`。
应用构建上下文使用源码白名单，项目目录和运行数据不会因 `COPY .` 被混入发布镜像。

## 日常启动

```bash
bash start.sh
```

```powershell
.\start.ps1
```

默认后台启动，已有应用/Worker 镜像直接复用，缺少时自动构建。重复执行不会重置数据库密码。
`--detach` / `-Detached` 保留兼容；需要持续看日志时使用 `--attach` / `-Attach`。
有活动任务时启动检查会阻止可能的重建；完成任务或在产品内取消后再试，不会强制杀任务。

默认打开：

- 前端：http://localhost:3000
- 后端健康检查：http://localhost:5000/api/healthz

模型不必部署前就配置。进入 **Settings → AI Models**，添加 API Key 或完成 Codex/Claude 登录，
验证通过后设置默认模型。部署程序不会代替用户完成登录，也不会自动切换已有默认模型。
应用服务健康不代表模型已授权，或所有 Specialist 的科学分析依赖都已安装。

## Windows 原位读取数据（WSL2 本机 Docker）

在 Windows 本机浏览器访问 `http://localhost:3000/workerspace`，展开项目列表，选择
**Open Windows folder…**。在原生窗口中选择一个本地数据文件夹，点击 **Open read-only**。
无需上传、复制或为每个文件夹重启服务。取消不会建项目。仅选择允许本机 BioGPT 实例和其用户
读取的数据；这不是用户之间的访问隔离，也不会限制你在资源管理器中自行修改源文件。

- 选中的内容显示为项目下的 `raw/`，例如 Windows 的 `D:\study\counts.csv` 对应
  Specialist 的 `/workspace/project_data/raw/counts.csv`。分析结果在项目的 `outputs/`，
  Studio 改图在 `studio/`。它们及任务元数据都保存在安装目录的 `files/` 下，原目录不写入。
- 同一路径重开复用项目，同名不同路径分开。授权按当前 Windows 用户和安装位置加密保存在
  `instance/windows-picker/approvals/`，不向网页返回原盘路径。WSL 重启后使用同一用户运行
  `bash start.sh` 重新连接。原目录移走或身份不一致时不会自动改绑，已有结果不删除。
- 需要项目安装在 Windows 盘、WSL2 现代内核、发行版内的 Docker Engine、Python 3 和 Windows
  PowerShell 互操作。启动器用 WSL root 在本安装的 `files/` 建立单向挂载传播点，动态加入
  只读绑定；未授予应用容器额外挂载权限。只支持本地固定盘的普通数据目录，不支持映射盘、
  快捷方式、系统目录、安装目录及其祖先。不要把密钥或其他无关数据放在所选目录中。
- 普通 Linux、远程浏览器和 Docker Desktop 独立虚拟机继续使用原项目选择方式。
  如需关闭新增入口，可在无任务时用 `BIOGPT_WINDOWS_FOLDERS=0 bash start.sh`；
  此开关不撤销已经批准并挂载的文件夹。

## 升级

先备份，等待任务结束，并在部署期间停止提交新任务，再拉取期望的分支/提交，然后执行 `deploy.sh` 或 `deploy.ps1`。
它们会重新构建镜像并重新加载应用服务，基础数据库卷保留。仅 `start` 不保证重建已有前端镜像。
不自动 `git pull`，避免混入未确认的版本或覆盖本地修改。

## npm 入口（可选，需要宿主机 Node）

```bash
npm start
npm run deploy
npm run up:detach
```

这些入口调用相同的 Bash/PowerShell 启动逻辑，不再绕过 MapCore。
管理命令 `npm run status`、`npm run logs`、`npm run down` 同样加载私有 MapCore 配置；
`down` 只停服务，不删除卷。无 Node 的用户可使用下面的 Compose 命令。

## 查看状态、日志和停止

在仓库目录执行，始终同时加载两个 env 和 Compose 文件：

```bash
docker compose --env-file .env --env-file instance/mapcore/deploy.env -f docker-compose.yml -f docker-compose.mapcore.yml ps
docker compose --env-file .env --env-file instance/mapcore/deploy.env -f docker-compose.yml -f docker-compose.mapcore.yml logs -f
docker compose --env-file .env --env-file instance/mapcore/deploy.env -f docker-compose.yml -f docker-compose.mapcore.yml down
```

不要只运行默认 `docker compose up`，那不会启用 MapCore overlay。
不要为了修复密码/启动错误删除数据库卷；丢失 `deploy.env` 时应从备份恢复。

## 持久化、备份和迁移

必须分别保护：

- `files/`、实际项目目录及其 `.biolab/`：源文件、成果、项目文件状态。
- `instance/`：设置、私密 Key、登录文件、Specialist 配置及部署数据库凭据。
- PostgreSQL 的 `mapcore_pg_data` 卷：任务、Plan、Run、Artifact、依赖和审计记录。
- `exports/`、`chroma_db/` 及需要的日志。
- Specialist 已保存的 Docker 环境镜像（通过镜像仓库或 `docker save/load` 单独迁移）。

已有 `scripts/mapcore_deployment.py backup` 可在配置好的 Python 环境中生成 SQL 备份，
并在独立临时数据库中演练恢复。仅复制仓库或 `instance/` 不等于备份 PostgreSQL。

一键部署安装的是应用平台，不会凭空恢复另一台机器的 Robin/CliExpert 私有配置、包环境或项目。
旧项目 authority 迁移必须单独核验；本入口不自动切换旧项目、不重建历史结果。

## 可选配置和边界

在 `.env` 或调用进程中设置端口/镜像；不填时保留原默认值：

- `BIOGPT_WEB_PORT=3000`、`BIOGPT_API_PORT=5000`、`BIOGPT_CODEX_LOGIN_PORT=1455`。
- `BIOGPT_BACKEND_IMAGE`、`BIOGPT_FRONTEND_IMAGE`、`BIOGPT_WORKER_BASE_IMAGE` 可覆盖镜像标签。
- `COMPOSE_PROJECT_NAME` 用于另起独立实例；不是迁移旧实例的办法。
- 多个实例共享一个 Docker daemon 不提供完整隔离；请使用独立 daemon，或至少关闭全局空闲/孤立容器回收器。
- 修改 Web 端口/访问域名时同步核对 `CORS_ALLOWED_ORIGINS`；Codex 登录回调端口也需匹配授权要求。

不要运行 `docker compose config` 并把完整输出公开，它含解析后的环境凭据。
构建可沿用 `HTTP_PROXY` / `HTTPS_PROXY`；模型与 Specialist 的运行代理仍在 Settings 管理。
脚本尊重 Docker 的构建器设置，不全局修改 daemon、镜像源、TLS 验证或代理安全策略。

当前目标是可信用户的单机工作台。服务能访问 Docker socket，不应未经认证、TLS 和网络访问控制
直接暴露到公网；这不是多租户 SaaS 的一键生产安全部署。

## 验证范围

`tests/test_deployment.py` 覆盖配置幂等/保密、失败退出、活动任务阻断、Linux 和 Windows 控制流程、
未知数据库版本拒绝升级。`tests/test_deployment_docker_e2e.py` 为显式启用的真实 Docker 测试：

```bash
BIOGPT_DEPLOY_E2E=1 .venv/bin/python -m pytest tests/test_deployment_docker_e2e.py -q
```

测试使用独立源码副本、空 PostgreSQL、随机端口/Compose 名和独立 Worker 标签，
验证首次启动、重复启动、停机后启动和记录/文件保留；复用本机已有应用镜像，不调用真实模型。
这不等于已在每种全新主机和网络条件下重复完成全量依赖下载。
