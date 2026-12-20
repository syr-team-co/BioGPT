# BioGPT for macOS · 内测版

## 拿到压缩包后

`BioGPT-macOS.zip` 包含 **BioGPT.app**，一份包同时提供 Apple 芯片与 Intel 的原生启动程序。
首次需要网络，建议预留 30 GB 以上磁盘空间。系统应在 [Docker Desktop 当前支持范围](https://docs.docker.com/desktop/setup/install/mac-install/)内。
不需要在 Mac 上手动装 Git、Python、Node.js、Go 或数据库。

> 这是本地交付的测试构建，没有 Apple Developer ID 签名和公证。macOS 可能阻止启动。
> 若出现“无法验证开发者”或完整性警告，请停止并向发布者索取受信版本，勿关闭 Gatekeeper 或清除安全标记。
> 此包未在 macOS 真机完成首次安装认证，不能当作可直接公开分发的正式版。

1. 核对来源和发布者提供的 SHA-256。用 Finder 解压，打开 **BioGPT.app**。首次会在默认浏览器打开本机安装页。
2. 如缺少 Docker Desktop，点击“下载 Docker 并继续”。启动器选择与芯片匹配的 Docker 官方磁盘映像，检查应用签名和系统批准状态，安装时由你确认 macOS 管理员授权。在 Docker Desktop 中自行阅读并接受适用条款、完成首次设置。已有 Docker Desktop 时不重新安装。
3. 安装器检查本机 Docker 上的 BioGPT。**已有部署**时核对原目录，选择“关联并打开”。不会复制数据或升级服务。**新部署**时会生成独立的 Compose 项目、端口和数据库密码，下载依赖，构建应用与基础 Specialist 镜像。下载和构建可能需要几十分钟。
4. 所有服务健康、任务运行器可用且工作区可访问后自动打开浏览器。进入 **Settings → AI Models** 登录或配置自己的 Key。安装包不包含其他人的密钥、项目、已保存的 Specialist 或分析数据。
5. 以后打开桌面的 **BioGPT**。未给桌面写入权限时，从个人“应用程序”打开。若安装进程仍在运行，请回到安装页；失败后可点“重试”。关闭工作区网页不会停止 Docker 服务或正在执行的任务。

### 数据与排障

- 个人应用位于 `~/Applications/BioGPT.app`（从系统应用目录打开时也可使用该副本）。
  安装记录在 `~/Library/Application Support/BioGPT/installation.json`，全新安装的应用与工作文件在同级的 `App/`。
  关联模式继续使用原路径、Docker 引擎、容器和卷。请勿靠删除目录、Docker 卷或重置 Docker 来排错。
- 仅面向可信的本机用户。新建服务的端口绑定本机回环地址。应用需要本地 Linux 容器和 Docker 套接字；
  不操作远程 Docker context，不会向已经存在的其他 Docker 主机或 Linux 虚拟机安装软件。
- 如果网络受限，在 Docker Desktop 中检查代理，确保能访问镜像仓库、依赖源及模型工具的官方下载地址。
  未通过 Docker 签名/公证校验或管理员拒绝授权时，安装会停止。可以从 Docker 官网安装并启动 Docker Desktop 后重试。
- 若检测到原部署不完整，请先找回原目录、数据、Docker 卷及服务。启动器不会以重建数据库来代替原部署。
- Mac 使用常规项目数据入口。不包含 Windows 专用的 WSL 文件夹挂载或文件监听程序。

## 维护者构建

从项目根目录执行。需要 Git、Node.js/npm、当前受支持的 Go（标准库，无第三方 Go 模块）。
前端依赖请遵循项目的 npm 锁。打包只写入 `.tmp` 和 `release/macos`，不会自动发布。

```sh
npm ci --prefix front_archive
npm ci --prefix packaging/macos
go -C packaging/macos test -count=1 ./...
go -C packaging/macos vet ./...
node packaging/macos/build.mjs
python -m pytest tests/test_macos_desktop.py
```

`--stage` 将成品保留在独立临时目录，`--payload-only` 只构建内部应用包。
发布文件为 `BioGPT-macOS.zip`，旁边有 SHA-256 和供复核的文件清单。
安装器使用 `packaging/desktop` 的白名单和独立依赖下载器，不打包 Docker Desktop；
安装时使用本机 Docker，从锁定的上游版本中选择 Linux amd64 或 arm64 的 Codex、Claude 和 CPU 版 PyTorch 工件。

### 真实环境验收

- Mac 上从解压目录执行 `./BioGPT.app/Contents/MacOS/BioGPT --verify`，只读核验当前架构和内部载荷。检查两种架构还可运行 `lipo -archs BioGPT.app/Contents/MacOS/BioGPT`。
- 在专用测试机或空白用户下，分别测试首次安装、Docker 首次授权、已有部署关联、重复启动、拒绝桌面写权限、网络中断后重试，以及保留数据重启。
- 可选 Docker 集成测试仅接受自己构建的受信 `BioGPT.zip`（非外层 ZIP）。先将 `BIOGPT_QA_ARCHIVE` 设为它的绝对路径，再执行
  `go -C packaging/macos test -count=1 -v -timeout=240m -run '^TestDockerSandbox$' .`。
  测试创建随机目录、项目名、端口、镜像与卷，只在核对所有权后回收本次资源。中断时保留现场，勿全局清理。

### 面向外部用户发布前（仅在受信 Mac 上由发布者进行）

1. 核对文件清单，在隔离目录解压；使用组织的 **Developer ID Application** 证书、Hardened Runtime、时间戳为
   `BioGPT.app` 做正式签名，再用 `codesign --verify --deep --strict --verbose=2 BioGPT.app` 验证。
2. 用 `ditto -c -k --keepParent BioGPT.app submit.zip` 制作送审包。
   由有权限的发布者决定是否把签名包提交给 Apple，用 Keychain 中的凭据运行 `xcrun notarytool submit` 并等待 Accepted。
   不要把私钥、密码、Apple ID 或密钥文件加入仓库、安装包或命令记录。
3. 对 **.app** 而非 ZIP 执行 `xcrun stapler staple BioGPT.app`，再用 `xcrun stapler validate BioGPT.app`
   和 `spctl --assess --type execute --verbose=2 BioGPT.app` 检查。重新压缩为新的发行 ZIP、重新生成 SHA-256 和清单。
   旧测试包的校验值不适用。使用有下载隔离标记的全新用户环境再做首次启动测试。
4. 详见 [Apple Developer ID](https://developer.apple.com/developer-id/) 和
   [Apple 公证工作流](https://developer.apple.com/documentation/security/customizing-the-notarization-workflow)。
   本仓库中的 `build.mjs` 不会自行签名、送审、公证或发布。
