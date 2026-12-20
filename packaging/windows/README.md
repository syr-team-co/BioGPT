# BioGPT for Windows

## 安装和日常使用

Windows x64。推荐更新过的 Windows 11、开启硬件虚拟化，使用 Linux 容器和带 Buildx、Compose v2 的 Docker。安装器使用 Windows
自带的 .NET Framework，不需要在新电脑安装 Git、Python、Node、R 或手动配置数据库。

1. 双击 `BioGPT-Setup.exe`。先核对提供方和 SHA-256。未签名版本仅适合经过验证的内部测试。
2. **现有安装**：选择“使用现有安装”，核对路径后点“创建快捷方式”。此方式只安装启动器，不升级、
   导入或复制旧项目。请选择空目录存放启动器，不要指向源代码目录。关联安装必须保留原目录及
   原 Docker 服务、卷与引擎。如果服务不完整，先恢复原部署，勿新建同名目录或空数据库。
3. **新电脑**：选择已有 Docker 环境，或同意在安装盘创建独立 Ubuntu 24.04。专用模式会安装
   Ubuntu 的 Docker、Buildx、Compose 和 Python 3。若 Windows 尚未启用 WSL，需要管理员确认，可能要重启；
   保存工作，重启后再次运行安装包。安装器不重启系统，不向原有 Linux 发行版安装软件。
4. 选一个固定盘的**空目录**。安装器默认优先 D 盘。预留至少 15 GB、建议 30 GB 以上。已有
   Docker 的镜像仍在其原来的 Docker 数据盘，不会随应用目录迁移。网络受限时请先配置 Docker
   代理。首次耗时取决于镜像源、系统包、Python 依赖和模型客户端下载速度。使用 WSL 的已有环境
   需要 Python 3 和可直接访问的本地 Docker 套接字。关机后 WSL 未运行，可从下拉框选“检查已有环境”。
   环境安装参考：[微软 WSL 安装指南](https://learn.microsoft.com/windows/wsl/install)、
   [WSL 命令参数](https://learn.microsoft.com/windows/wsl/basic-commands)、
   [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/)。
5. 安装完成会打开浏览器。进入 **Settings → AI Models** 自己登录或添加密钥。以后双击
   桌面 **BioGPT** 即可。重复双击不会重建健康服务。安装中断后，用已生成的快捷方式重试。
   若未生成快捷方式，重新运行安装包并选择原安装位置。

仅在本机受信用户间使用。Windows 文件夹只读直连需安装在 Windows 盘、由 WSL2 发行版内的
Docker Engine 提供服务；Docker Desktop 模式使用常规项目目录。新安装的 Web、API 和授权端口
仅对回环地址开放。默认端口冲突时自动改用可用端口，无需手动记地址。

## 遇到问题

- **下载代理**：新安装可以在窗口下方填写不含用户名、密码或路径的 HTTP(S) 代理地址。
  仅传给本次服务镜像构建，不持久化、不修改系统设置，不接管模型代理。填写回环地址时，
  Docker Desktop 使用 `host.docker.internal`；WSL NAT 会改用私有网关。代理须允许该环境连接。
  安装 WSL、Ubuntu 以及 Docker 拉取基础镜像仍走各自的网络。
- **下载中断**：可直接点“重试”。下次从图标打开时如果仍需代理，请重新设置。
  清除 Docker 构建缓存后将无法复用其中的下载分段。不要为重试而删除旧项目或数据库卷。
- **旧电脑**：关联模式使用原安装中的文件和镜像，不会用 EXE 内的代码升级它。程序不会主动
  重启正在运行的服务，也不会强制恢复手动暂停的容器。不再使用时可以删除桌面快捷方式；
  快捷方式不是数据备份。新安装的数据分布于安装目录与 Docker 卷，请勿删除目录或注销发行版。

## 构建（维护人员）

在可信的 Windows x64 工作区运行。需要 Git、Node 20+、已按锁文件安装的 Windows 版
`front_archive` 依赖，以及 .NET Framework 4.8 的系统编译器。不要从来源不明的分支打包。
在项目根目录执行：

```powershell
node packaging/windows/build.mjs
```

输出到 `release/windows/`：单文件安装器、`.sha256` 以及 `.manifest.json`。加 `--stage` 可
只写入新的临时构建目录。构建时重编译页面、打包前端代理、编译图形程序，并运行压缩包、
目录及界面自检。优先读取仓库根目录的 LICENSE 和 THIRD_PARTY_NOTICES.md，缺失时使用
`notices/` 内的公开版原文。构建没有上传或发布步骤。发布前应人工审核清单和第三方条款，
使用自己的代码签名证书签署 EXE，**签名后重算校验值**。

```powershell
.\release\windows\BioGPT-Setup.exe --verify | Out-String
.\release\windows\BioGPT-Setup.exe --diagnose | Out-String
Get-FileHash .\release\windows\BioGPT-Setup.exe -Algorithm SHA256
```

`--verify` 在内存中校验内嵌载荷，不解压。校验值不代替发布者身份签名。
`--diagnose` 枚举已经在运行的 WSL 发行版，检查本机 BioGPT 服务标识，不读取账号。
首次安装使用原 Compose 拓扑和 Windows 专用 Dockerfile 部署后端、独立 Runner、Redis 和 PostgreSQL，
使用项目锁定的 CLI 版本和 Python 依赖，大文件分段下载后核对哈希，系统包、Python 包在镜像源失败时重试官方源，
使用已打包网页与代理创建前端镜像。不会导出本地私有镜像或下载其他未验证的 BioGPT 镜像。
此版不自动升级和删除旧版本。

## 隔离回归（维护人员）

离线单测：`python -m pytest tests/test_windows_desktop.py tests/test_windows_folders.py tests/test_deployment.py`。
构建脚本同时运行 .NET 自检。仅在准备好运行真实 Docker 的测试机时执行：

```powershell
.\packaging\windows\test-install.ps1 -Distro Ubuntu-24.04 -ColdRestart
```

如需临时下载代理，可在测试进程中设置 `BIOGPT_INSTALL_PROXY`。此测试使用随机的
`BioGPT-QA-…` 目录、端口、Compose 名、数据库、镜像和临时快捷方式，不打开浏览器，不修改当前桌面。
`-ColdRestart` 只停止本次创建并且目录、标签、ID 均已核实的测试容器。脚本保留测试目录及实例，
便于排查。测试结束后应按输出的确切路径和 Compose 名检查并单独回收，切勿做全局清理。
