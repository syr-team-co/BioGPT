# Project 文件变更

## MapCore projects: unified File Service (current)

This section supersedes the legacy implementation notes below for projects with
a `.biolab/mapcore/binding.json` authority marker. No new System or Engine is added.

- File Manager save / same-name upload stages new bytes, takes a SQL path lease,
  retains old content in `.biolab/mapcore/content/<operation>/before`, and publishes
  the verified write receipt. Rename, folder creation and recoverable deletion use
  the same File Service. Human button actions do not require a second Chat approval.
- Task and artifact identities remain stable. Modified outputs retain their original
  execution digest, but become unavailable as verified evidence until revalidated.
  File edits do not change plan editions, run status, or human milestone acceptance.
- Linux inotify and Windows FileSystemWatcher submit hints to a durable SQL inbox.
  File Service verifies the actual filesystem, deduplicates notifications, updates
  the location index and records `file.external_observed`. Awareness delivers those
  events through existing Chat Session cursors; no extra LLM calls are required.
- External actor identity is unknown. No backup of externally overwritten/deleted
  bytes is promised. A move is associated only when one unambiguous filesystem
  identity matches; cross-filesystem or ambiguous cases remain deletion/creation.
  Script contents and embedded paths are not rewritten.
- There is no periodic disk reconciliation. Startup, notification loss/overflow,
  explicit file access/refresh, and Runtime launch/exit/publication trigger checks.
  Polling the SQL notification inbox or tree revision is not a filesystem scan.
  The floating tree refreshes when that revision changes, preserving expanded folders.
- File Service blocks changes to active/approved run inputs and outputs. External
  editors cannot be physically locked by this service: Runtime verifies pinned
  artifact contents and concrete raw-input metadata at launch/exit. Descriptive/glob
  raw inputs cannot provide the same precise boundary. A changed input prevents
  successful result acceptance; existing output files remain available for inspection.

Windows/WSL deployment:

```powershell
powershell -NoProfile -File scripts/start-file-watch.ps1 -Workspace D:\syrBioGPT
```

The MapCore deployment wrapper starts this singleton hidden host listener after
`compose up` / `compose restart` under WSL. It uses a private ignored
`instance/file-watch-token`; only path notifications are accepted by its endpoint.
On restarting Windows, start the stack with the wrapper or run the command above.
The listener retries unacknowledged batches and requests recovery when restarted.
It must be running for timely Windows-side notifications; access/startup checks
remain available if it is stopped. Hidden/control files and symlinks are excluded.

Tests: `test_mapcore_content.py`, `test_mapcore_file_watch.py`, existing MapCore
file/lifecycle/Runtime tests, and `scripts/mapcore_file_watch_probe.py` for isolated
Windows-to-container notification verification. The probe creates and removes only
its own uniquely named temporary project.

## Legacy projects (pre-MapCore reference)

实现位置：现有文件服务 + Specialist 工具注册 + Runtime 后台执行 + Observer 事件。没有新增 System 或 Engine。

## 用户入口

- Project 浮动文件树 → **文件变更历史**。预览合并、移动/重命名、回收文件，确认后后台执行。
- Specialist Chat 和项目执行循环都注册 `project_files`，由 LLM 选择工具和精确路径；不是正则解析聊天。
- 同一个工具支持 `history / receipt / merge / move / trash / undo / stop / resume`，以及已有的读取、文本写入、复制。
- 不生成分析任务卡。模型只能提交预览，批准入口只在 UI。Chat 中显示小型状态行；项目历史可跨 Specialist 查看。

## 文件、任务和证据的边界

`action_id / artifact_id / producer_execution_run_id` 不因移动改变。
位置索引位于 `.biolab/session_engine/project_file_ops/locations.json`；执行回执、合同、任务状态、用户验收不重写。
依赖解析、共享任务查询及任务卡输出清单读取当前位置；输出目录的物理包含关系不再被当成文件的来源关系。
旧任务规划如果引用已移动/回收的输入，确认/调度时会要求更新规划并重新确认，不静默修改签署内容。

例：将 T013 的结果合并进 T012：

1. Specialist 调用 `project_files(operation="merge", path="outputs/T013_...", destination="outputs/T012_...")`。
2. 服务生成精确逐文件清单，记录文件指纹、不可变计划哈希和 15 分钟有效期。
3. 用户看到清单后确认。已有同名文件不覆盖，源文件增加 `__from_<source>_<n>` 后缀。
4. 现有持久化 Runtime runner 对逐个文件做 SHA-256、无覆盖发布、移除旧位置、登记新位置。
5. Observer 保存操作 ID、计划哈希、状态、进度等精简事件；完整逐文件路径/校验值在服务回执中。
6. T013 仍是这些文件的生产者。T012 cancelled 不会变成 completed，T013 completed 也不会被取消。

文件合并不是任务合并。`task_card.json / contract.json / run.json / events.jsonl`、隐藏目录保留在原处；原目录也保留。这里不删除任务卡。

## 恢复与并发

- 操作状态：pending → queued → running → succeeded；中断或错误显示 stopped / partial / failed。
- 部分完成不假装整体回滚；可按原操作 ID 继续，或提交反向操作预览。
- 删除结果文件进入本操作回收区。恢复/撤销也需要精确确认，目标已有新文件或内容变化时拒绝覆盖。
- 运行中的任务输入和输出均锁定；文件变更执行期间同路径新任务不能确认/调度。
- 项目 Shell 使用 Landlock 写入边界，只能写当前服务端选定的任务输出目录，不能绕过文件工具修改历史结果。Quick Exec 继续只读。Manage Specialist 环境管理不套用该项目写入限制。
- 项目 Shell 的权限/时间戳/挂载等元数据修改被禁止；需要此类操作的安装或环境维护应到 Manage Specialist。此边界不是通用容器网络/进程沙箱。
- 已重组任务的旧版整目录移动/删除接口拒绝操作，避免误删其他任务移入的文件。用本入口管理文件；任务归档/物理文件转移保持分离。

## 当前范围和限制

- 支持同一项目 `outputs/` 内的普通结果文件；原始输入受保护。不支持跨文件系统移动、符号链接、永久清空回收区。
- 每次最多 10000 个文件，不受旧 Quick Exec 的 256 MiB / 60 秒限制。大文件哈希在后台计算，历史列表只读小型摘要，不扫描结果内容。
- 清单外在确认后新增的文件不会被移动；已列文件在确认时/执行时重新检查。读到历史成功回执不等于文件未来永远未变。
- 文件内容里的旧路径（R 脚本、Markdown 相对图片链接、RDS 内路径）不会被自动重写；可能需要另行修订。
- 外部手工移动、chmod、内容改写没有伪造历史：当前版本不自动猜测其新位置，也不承诺撤销这些系统外操作。
- Undo 不是完整 Git：不保存所有中间分析文件版本，不提供分支、自动文本合并或无限历史快照。

## 验证

单元/回归覆盖精确确认、重名文件、共享生产者索引、任务状态不变、恢复冲突、活动输入锁、停止续做、崩溃恢复、工具注册和目录清单。
`TEST_FILE_CHANGE_DOCKER=1` 启用不挂载用户目录的一次性容器写入隔离测试。
`scripts/check_file_change_runtime.py` 在 Docker backend 中创建 `/app/tmp/file-change-smoke-*` 临时夹，验证真实持久化 runner 的合并及撤销；测试夹保留便于检查，不触碰真实项目数据。
