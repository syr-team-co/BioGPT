# 任务卡与结果目录联动归并

这是 Session 任务管理与现有文件变更服务的协调操作，不新增 Engine。

- Specialist Chat 与 Tool Call loop 都注册 `project_tasks`。`merge` 接收用户选择的主/来源 action_id、各自版本及原因；先用 `query_project_tasks` 获取准确身份。
- 工具只能生成预览。前端「项目文件 → 任务文件夹 → 任务归并」可选择两张卡；Chat 发起的预览在文件变更面板确认。批准复用 UI-only decision API。
- `project_files.merge` 仍然只合并普通结果文件，不归并任务。
- `project_tasks` 操作：merge / history / receipt / stop_merge / resume_merge / undo。`resume_merge` 只恢复按 operation_id 标识的归并，不是分析续作；旧持久化 stop/resume 调用仅保留后台兼容。创建、编辑、增量更新、续做、重跑仍复用现有 execution_action 与任务文件 API。
- 文件夹面板不再提供“准备续作”和“重新扫描”。目录自动同步；要继续分析，在 Specialist Chat 中说明任务，由现有 execution_action 流程生成需要确认的续作规划。
- 归并下拉保留尚不能归并的任务并注明原因（如“有待确认规划，尚不能归并”），不会自动撤销其规划、运行或绕过确认。已回收和已并入其他卡的任务仍在各自历史入口查看。
- 画布以当前 Session Action 状态为准，旧运行的 cancelled 事件不能隐藏新的 awaiting_confirmation 版本。

## 数据与历史

主任务保持 action_id/task_no。来源任务保存 `merged_into_action_id`，不再独立显示，但原编号可查询。主任务的 `merged_sources` 关联原执行段，历史选择器可以读取来源 run 的原始 Tool Calls。原合同、回执、生产者身份和用户验收不改写。

普通结果实际移入主任务目录。同名文件保留两份，预览列出新名称。来源控制文件和隐藏文件归入主目录 `history/<source_action_id>/`；`task_card.json` 保存为 `task_card.snapshot.json`，不会被文件夹扫描误认成新任务。成功后仅删除已清空的来源目录，不递归删除未知内容。

主卡展示整体待核验，原执行段的 failed/cancelled/completed 状态保持原样。归并成功不授予科学验证成功或 Project Map 人工验收。之后可在主卡准备新一次续作/修订，读取原结果并重新验证。

## 一致性与恢复

复用 file_change_service 不可变清单/hash、文件指纹、UI 确认、持久化 Runtime runner、逐文件无覆盖发布、SHA-256 校验和位置索引。

后台移动结束后，在项目锁内写入可重放的元数据提交记录，再更新 Session/任务索引/画布。来源任务和目录在移动途中保留；未完成的归并会保持资源锁，必须继续或撤销，不允许另一个分析写入同一范围。停止/失败不会假装全量回滚。进度、失败原因和可恢复状态由同一操作回执提供。

撤销先生成反向清单，检查任务版本、规划及文件指纹；不覆盖后续编辑。未完成的文件发布必须先继续至可确认状态再撤销。没有无限时间的 Git 快照保证。

## 第一版边界

- 每次两张，同一项目，terminal 状态，来源与目标都不能已有另一层归并；嵌套归并先撤销旧归并。不按名称自动判断是续作，用户确认负责指定主卡与范围。
- 运行、确认后排队、审阅中的任务及其输入不可移动；存在未确认新规划时先解决规划。跨 Specialist 的历史可以归并，但不会修改原 Specialist 身份。
- 只支持同一文件系统、outputs 下无符号链接的普通文件，最多 10000 项。来源产物已移动到目录外时需先恢复对应文件变更，避免只归并一半结果。
- 文件内嵌路径（报告、脚本、RDS 等）不自动重写；预览明确提示，冲突重命名列入清单。文件内容引用可能需要后续修订。
- 原冻结输入不静默改写。旧路径引用在确认新分析前需刷新规划；生产者 action_id/run_id 不改。画布将来源外部连线投影到主卡，内部续作边不作为自依赖显示。
- 主任务整体删除/迁移仍受已有重组结果保护；先撤销归并再执行旧版整目录删除/迁移，避免误操作。

## 验证

`tests/test_task_merge_service.py` 覆盖跨 Specialist 归并、真实文件移动、历史/来源保留、冲突、锁、停止继续、撤销、外部修改拒绝、元数据提交重试、只读共享查询。

`scripts/check_task_merge_runtime.py` 使用 `/app/tmp/task-merge-smoke-*` 新建测试目录，验证真实 Docker durable runner、Observer 和画布投影以及撤销。保留测试夹供检查，不移动用户项目结果。

文件树改为受控展开和加载状态；刷新重取展开目录，失败保留旧树，并以请求版本防止过期响应覆盖。
