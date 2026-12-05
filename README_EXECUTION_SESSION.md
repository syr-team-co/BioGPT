# Execution Action Session

当前 BioLab 只使用统一的 **Execution Action Session** 协议。

它保存一个 Specialist 在项目中的全部 Action，并负责：

- `actions`：历史与当前任务卡；
- `active_action_ids`：待确认、排队、运行或复核中的 Action；
- `runtime_slots`：同一 Specialist 的并发资源槽；
- Tool Call、结果、产物目录与审计状态；
- Action 版本和 `action_hash`，保证用户确认的任务规划与实际执行一致。

Session 是控制面记录，不是聊天 Session，也不再按 Worker 类型固定 Python/R。具体工具、语言和命令由确认后的 Action 交给 Runtime 执行。

## 统一 API

- `GET /api/worker/execution-session/actions`：读取完整 Action Session；纯读取，不探测 Runtime、不重算任务图。
- `POST /api/worker/execution-session/actions/confirm`：确认精确版本和哈希后执行。
- `POST /api/worker/execution-session/actions/stop`：停止一个已运行 Action并保留阶段产物。
- `POST /api/worker/execution-session/actions/cancel`：取消一个未运行 Action。

旧的 `/api/worker/execution_session/*`、`/api/worker/execute_task` 和
`/api/worker/execute_task_sync` 已删除；历史旧任务仅供查看，不能重新执行。

## 持久化位置

```text
<project>/.biolab/sessions/execution/<session_id>/
  session.json
  kernel_state.json
  steps.json
  checkpoints.json
```

新 Session 使用：

- `schema_version = 2`
- `session_protocol = execution_action_v1`

历史 Session 通过 `scripts/migrate_execution_sessions_v2.py` 一次性迁移。读取接口不得顺便修改、修复或迁移 Session。

## MapCore 主执行链路的任务合同与验收

MapCore 项目由 `services/runtime/mapcore_runner.py` 执行，不走旧的 Tool Call 回调发布分支。

- 确认 Run 时，将任务保存的 `source_request`（最多 8,000 字符）与 Plan 一起写入不可变的 Execution Contract，并纳入 `approval_hash`。Task Agent 和成果验收均使用这份冻结文本，不在运行中读取或回填最新聊天内容。
- Specialist Chat 更新／重新生成规划时，由服务端绑定本轮用户原话；不能拿模型改写的 `request`／`change_summary` 冒充。新版本使用本轮原话，旧 Run 的冻结合同不变；没有原话的兼容调用不会清空已有需求。
- 有原始需求的新合同必须先通过验收，再登记、发布成果。执行完成后先核验 `.work` 中的实际文件，再对照原始需求检查；`passed`／`repaired` 才能进入发布。模型不可用、格式错误、验收关闭或未通过，均保留私有阶段文件并进入 `needs_attention`，不覆盖旧成果。
- 可小修复的问题最多执行一次文本修复与一次复查，不重跑分析。File Service 仅允许修改当前已退出、尚未发布 Run 的工作目录；校验原哈希、防路径逃逸与链接写入，保存修复前备份和操作审计。修复后重新核验实际文件并记录新哈希，不能沿用旧的 `finish_task` 证据冒充新结果。
- 验收使用该 Run 已绑定的模型，不随 Settings 默认模型变化；取消、中断或换 Run 后，迟到的验收回复无权发布。发布恢复复用已持久化的验收凭据，不重跑分析或验收修复；验收中途崩溃且尚无最终凭据时保留文件、报告需要处理，不自动重复修复。
- 历史冻结合同不补写、不迁移；没有 `acceptance_required` 的历史 Run 保持原执行和恢复逻辑。现有正式成果及版本记录不会因本功能被重新验收或重写。

这里的成果验收不是人工里程碑接受，也不等于科学结论被独立验证。任务文件存在性、Run 归属和哈希由 File Service 负责；小范围格式／交付约束由模型对照提供的证据检查。

## 性能观察与会话内复用（P0 / P1）

- Specialist Chat 按独立聊天上下文、Task Agent 按 Run 隔离原生 Claude / Codex 进程。只有完整响应已写入持久化 resume 游标，进程才可复用；模型、指令、代理、配置或游标变化时重新启动。暂停、取消、超时、非法响应不会保留不确定进程，也不会自动重放工具。工具仍只能经 BioGPT 执行和 File Service 授权。
- 原生空闲进程默认 120 秒回收，每个服务进程最多保留 8 个；可用 `BIOGPT_NATIVE_PROCESS_IDLE_SECONDS`、`BIOGPT_NATIVE_PROCESS_CAPACITY` 调整。空闲回收不删除已提交的 resume 上下文；进程退出后仍可按既有恢复规则继续。不是永久保活 Specialist 容器。
- API / Codex 上游连接池按会话、连接配置、凭据及代理隔离，空闲连接有容量与 TTL 限制；取消只关闭当前请求的响应，不能关闭其他请求或下一轮复用的连接。
- 执行 Plan 只生成去重后的上下文投影：仅当 `instruction` 与完整步骤拼接完全相同时省略重复字段，冻结合同、审批哈希、来源需求和已有成果不变。控制热轮询只读取权威 Run 控制字段，不再构建整张任务卡；工具执行与发布边界仍保留完整授权检查。
- 性能追踪默认写到平台 `instance/performance/`，不写入项目目录。只记录哈希化的会话标识、阶段耗时、模型用量及复用指标，不保存提示词、工具参数／输出或密钥。单条追踪限 512 KiB，自动保留近期有界记录；`BIOGPT_PERFORMANCE_TRACE=0` 可关闭，`BIOGPT_PERFORMANCE_DIR` 可配置专用目录。日志不可用不得阻塞执行。
- 使用 `python scripts/report_performance.py` 汇总实际完成时间、模型轮次、进程／连接复用及输入输出用量；可加 `--entry specialist_chat` 或 `--entry task_agent`。阶段跨度可嵌套，各阶段中位数不可相加为总中位数。对比必须采用相同交付要求、配对题目及实际完成时间，不把测试驱动的轮询等待当成产品耗时。
- MapCore 的同一个 Run 复用同一个性能追踪文件，各次恢复尝试有独立 `attempt_id`。无实际工作的调度轮询不生成文件；相同的启动前恢复错误按分钟合并并记录被合并次数，真实模型／工具／发布工作仍实时记录。活跃追踪不被清理器挤出，单文件上限跨恢复尝试共同生效。
- 前台退出核查使用与分析启动相同的容器默认 UID，而非强制 root。既有只读的 root `.stop` 标记只核验并保留，不改权限／时间戳，不重新允许启动；符号链接、硬链接及异常所有者拒绝。无法读取潜在 Run 进程环境时继续失败关闭，不以忽略权限错误伪造退出证明。

## 三阶段增量架构：证据交接、分层合同、共用能力内核

这不是把所有任务合成一个聊天执行器。Specialist 身份保持统一，Chat 与每个 Run 的会话、权限、控制和原生 resume 游标仍独立。新代码不扫描回填历史任务、不重写旧合同、不重新发布已有成果。

### 阶段 1：可追溯的证据交接

- 新 Plan 可用 `evidence_sources` 选择当前绑定 Chat 的真实回执或用户原文；模型只提供来源身份及候选摘要，不能提交“已验证”状态、文件权限或伪造依赖指纹。保存前在 SQL 写事务之外解析，跨项目、Specialist、Chat 或已清空代际的来源拒绝。
- 服务端封存 `execution_handoff.v1`、原始来源快照与 digest，作为 Plan 的私有 `execution_context` 保存，确认时进入冻结合同。任务卡只收到来源计数和 digest，不复制整个聊天记录或巨大工具输出。
- Run 注入最多 6,000 字符的证据索引；需要原回执时调用只读 `read_execution_evidence` 分页读取。来源真实不代表候选解释或科学结论已验证。
- 新的完整小文件读取（至多 12,000 字节）可在观察时保存 SHA-256；启动时仅检查选中证据的依赖，不扫描全项目。大文件分页、旧回执或缺少环境 generation 的观察标记 `unknown`，不在确认时补算一个新哈希冒充旧证据有效。依赖失效时要求定点复核。

### 阶段 2：有版本的分层合同

- Plan 的可选 `execution_semantics` 分开记录 `requirements`、`advisory_steps`、`assumptions`、`allowed_adjustments`。Specialist 新增明确要求必须附当前用户原文中的精确 `source_quote`；人类 Edit 添加的要求记录为 `human_form`，不能把模型的确认字段当成用户授权。
- 只允许明确委托的 `implementation`、`environment_setup`、`presentation` 调整。人群、样本筛选、终点、分母、单位、统计模型、用户指定方法以及输入／输出授权不能借此静默改变。具有实质意义的低风险修正可调用 `record_execution_decision`，引用本 Run 的成功工具回执或冻结证据；决策有界追加到 Run 审计，不改合同和文件授权，也不要求每个普通命令增加一次模型轮次。
- v2 原始请求原样保存，最多 200,000 字符；超限拒绝并要求附件，不静默截断。Task 执行及发布前验收使用同一完整原文和合同分层。旧 v1 的 8,000 字符行为不变。
- 前端仅对已有 v2 Plan 显示明确要求、假设和允许调整的编辑／查看项；旧客户端省略新字段时保留已有 v2 内容。保存仍不启动，Run 仍需人类确认精确版本和审批哈希。

### 阶段 3：共用内核但不共用可变 Run 会话

- `shared/agent_kernel.py` 被 Specialist Chat 与 Task 的实际循环共用，负责模型轮次的前后控制检查、同一工具协议校验以及 scope + call ID + 参数指纹的回执防重复。它不选择默认模型、不授予文件权限、不发布成果。
- Chat 保存 Plan 成功即结束，不自动执行；Task 仍必须取得 `finish_task` 的实际文件验收凭据。原生 Claude／Codex 的会话复用和其他模型适配保持各自实现，不增加额外模型请求。
- Pause 等待当前工具安全结束后确认，Continue 保留同一个 Run；业务 Resume 仍是新的续作 Run，复用断点和证据而非共享 Chat 可变会话。取消只经现有 File Service 处理当前 Run 的阶段文件，历史发布结果不动；并发仍由原资源槽管理，没有新增 Specialist 全局执行锁。

### 灰度与回退

- `BIOGPT_CONTRACT_V2=1`：在 MapCore Chat 工具目录暴露新 Plan 字段；显式提交 `execution_semantics` 才创建／升级为 v2。默认 `0`，未升级旧 Plan 的形状与哈希语义不变。非 MapCore 项目不暴露、不接受 v2。
- `BIOGPT_AGENT_KERNEL_V2=1`：新 Chat turn 使用共用内核；新确认的 v2 Run 固定 `execution_engine_version=shared-v1`。默认 `0` 时 v2 可使用新版合同投影配合原循环；无版本的旧 Run 始终走原路径。
- 合同同时固定 `contract_schema_version=2`、`tool_policy_version=task-v2`、`context_projection_version=contract-v2`。关闭开关只影响后续准入，不改变已绑定 Run、Pause/Continue 或 Resume 的引擎／政策版本；未知版本失败关闭，不重放工具。
- 本轮验收使用临时 SQLite／临时项目文件和合成模型适配器，不操作真实项目和已有结果。常规回归覆盖 Chat/Task、native/JSON、并发、暂停／取消／Resume、完成验收和发布。`tests/test_project_write_boundary.py` 是需显式启用的隔离 Docker 测试，不应把跳过视为已运行。

### 模型假设的有证据纠正（evidence-v1）

- 新保存的 v2 Plan 由服务器记录 `assumption_resolution_policy_version=evidence-v1`；`BIOGPT_ASSUMPTION_RESOLUTION=0` 可关闭后续准入（默认开启，但仍以 v2 准入为前提）。历史 Plan 不回填，旧合同的工具目录与行为不升级，Resume 固定继承原合同有／无此策略。
- 用户原文、明确人工要求和文件授权保持不变。`user_quote` 只证明引句来源，模型转述不得扩写成用户没有提出的新限制。未验证的人群／量纲／分母等解释应列为假设；只有列明假设可凭数据定义或来源证据纠正，不能借此扩大研究问题或文件权限。证据不能消除的实质歧义仍需用户确认，不按评分答案或更好看的结果选择口径。
- `finish_task` 可选附带 `assumption_resolutions`（每次至多 5 条、有总预算）：稳定假设 ID、采用解释、原因、证据引句和用户约束核对。新 JSON 工具回复显示真实 `call_id`，便于引用；不增加独立工具往返。先验证实际文件，再将证据来源、产物指纹和待验收记录追加到 Run；Pause、Cancel、失效 claim、失败／跨 Run 回执均拒绝。
- 引句必须对应本 Run 成功工具输出，或启动时已验证新鲜的冻结来源；陈旧／未知来源须定点复核。同 Plan Resume 可继承封存记录、通过明确 decision ID 引用旧引句，不能读取任意其他 Run 来充当证据；新 Plan 和重新运行不继承旧定义。
- 来源真实不是科学正确。既有验收轮同时检查纠正是否有证据、符合原文、与实际主分析结果一致，并必须显式返回 `assumption_resolutions_verified=true` 才可发布。格式修复不得改科学数值；审核失败、缺失或断连不发布。没有纠正的普通任务不增加模型轮次，也没有取消原来的完成／文件保护检查。
- 以上减少“固守第一次猜测”的机制问题，不承诺单靠合同就提高科学正确率；仍需用统一输入、镜像和交付要求的隔离复测验证效果。

### 实验性轻量路径（lean-v1，默认关闭）

#### 可选主分析证据（analysis-selection-v1，默认关闭）

新 Run 可在 `start-preview` 与人工 confirm 中同时显式传入 `analysis_selection_policy={"version":"analysis-selection-v1","path":"deliverables/analysis_selection.json","answer_field":"answer"}`。新准入同时需要 `BIOGPT_LEAN_EXECUTION=1`、`BIOGPT_LEAN_ANALYSIS_SELECTION=1` 和 `execution_profile=lean-v1`。`answer_field` 可省略（纯文件任务）；提供时必须对应同次确认的 `delivery_checks.json_schema.required` 中字段，答案文件路径由冻结 delivery check 确定。策略进入审批哈希和冻结合同，不属于模型 Plan schema；无字段的现有 standard/lean Run 不新增要求，Resume 必须继承原策略及其缺省状态，不能借 Resume 升级。

证据与原分析脚本一并生成：记录参数的声明来源、实现与必要的模型元数据、主分析选择规则、实际候选/结果 CSV 和最终 JSON 的对应关系。`finish_task` 在已有 File Service 核验后、有成功收据之前执行有界确定性检查；错误回到同一上下文，沿用原拒绝上限。正常完成不新增模型调用。发布前再次核对文件和证据，既有暂停、取消、续作、文件边界不变。

此策略不是科学审稿：原文引用仅验证引用确实存在，不证明语义蕴含；模型默认值明确保存为 `provisional_unvalidated`。只验证已声明且适用范围有限的选择规则、单位/舍入/答案一致性，不保证比较组在科学上合理、不自动证明数据或指标计算正确。不得一律选最低 AIC、追求显著性或利用评分答案。仅当必要且廉价时在原脚本中做少量比较，不要求大任务全量网格搜索。明确没有模型选择的任务可声明 `not_applicable`，但不能因此免除冻结的答案绑定。

首次实现覆盖有界 UTF-8 JSON/CSV；不执行证据中的代码、公式、路径表达式或远程 schema。证据必须来自本次 Run 的已核验文件；目录遍历、非唯一行/列、重复 JSON 键、非有限数和错误文件哈希均拒绝。验收收据明确标记 `scientific_validation=false`，并保留 provisional defaults，不能宣传为科学正确性认证。当前只有实验 API 入口，未启用生产默认或增加前端开关。

#### 可选证据与上下文优化（analysis-selection-v2，仍默认关闭）

- 在同样的实验 `start-preview` / 人工 confirm 接口中，将 `analysis_selection_policy.version` 明确设为 `analysis-selection-v2`；仍需 `execution_profile=lean-v1` 及两个原有准入开关。`lean-v2` 只是内部提示渲染标记，不是新的 API profile。选择进入冻结合同和审批哈希。旧 standard/v1、进行中的 Run 和 Resume 不自动升级；回退开关不改变已冻结版本。
- 冻结了答案字段时，模型可省略 `result.answer_path` / `answer_field`，由服务器在校验副本中绑定。显式答案路径只能唯一解析到冻结文件；字段仍需精确匹配。证据路径可相对 Run 根或证据 JSON 所在目录，但必须在本 Run 已核验文件中唯一匹配。歧义、其他目标、缺少收据、越界及链接保护不放宽；归一化记录进收据，不重写原产物。
- 数值新增 `significant_figures`（1–15），与 `decimal_places`（0–12）二选一；保留 `half_even` / `half_up` 和现有单位转换限制。最近选项仍用换算后、显示舍入前的值。新增格式支持不代替科学计算，也不允许为命中选项而改精度。
- 可选 `sensitivity` 只描述已经计算的 2–16 个合理替代方案，不要求正常任务额外运行一轮模型或敏感性分析。逐行核对实际值与同一换算/舍入/选项映射；主行必须对应绑定结果。若最终答案改变，不能仅以模型默认做法解决，必须引用用户要求、数据定义或方法来源；未解决则保留工作并报告 blocked。引用及比较表均纳入实际文件哈希证据。
- 这仍只检查已声明事实的一致性和引句存在，不能发现未声明的比较、判断引句是否真正支持方法、独立证明计算或科学口径正确。收据始终标记 `scientific_validation=false`，不得把“引用存在”表述为“科学验收通过”。
- 仅此新版本将稳定平台规则、完整工具目录与 Specialist 配置放在动态 Run 信息之前；写入根、实例/模型路由、目录快照和摘要仍保留为系统约束。原文仅在逐字重复时引用去重，不缩减原有 Skills/TOOLS/MEMORY 注入预算，不共享不同 Run 的原生会话。目录快照单独后置后，个别原先截断的配置可能多保留至多约 1,200 字符；主要目标是稳定缓存前缀，不保证所有提示总长度下降。
- 仅用合成/隔离回归验证机械正确性、控制与兼容性；真实缓存命中、端到端提速及科学正确率须另行冻结协议、做隔离对照，不能从单元测试推断。题目预检工具见 `performance_TEST/analysis_optimization_20261119/README.txt`，只报告疑点、不改 gold、不自动删题，不重写旧实验。

#### 轻量路径基础和兼容性

- `BIOGPT_LEAN_EXECUTION=1` 仅开放新 Run 的显式选择，不改变默认流程。`start-preview` 和人工 confirm 同时传 `execution_profile=lean-v1`；选择与可选 `delivery_checks` 进入同一个审批哈希和冻结合同。省略仍是 standard，模型的 Plan schema 不提供此开关。
- `POST /api/mapcore/lean-plan` 是本地人工实验入口：必须给出完整 `source_request`、标题、已有输入路径、预期输出以及当前项目已绑定的 Specialist。只建立最小待确认草案，不调用规划模型、不猜路径或科学口径、不启动执行。需要发现输入或讨论范围的聊天继续使用原流程。它不是将 Chat 的可变会话直接交给 Run。
- Run 仍使用同一能力内核、Specialist 配置／Skills／环境、工具目录、暂停／取消和文件保护。轻量投影只去掉管理页面说明和无条件全项目概览；地图查询仍可按需调用，原文、冻结权限、证据和续作收据保留。
- 人工可在确认时冻结 `delivery_checks={schema:"json-object-v1",path:"deliverables/final_answer.json",json_schema:...}`。仅支持有界对象和标量字段的 type／enum／const／required 检查，不执行任意验证代码。先走完整 File Service 归属、全部预期交付及哈希核验，再读取同一 Run 的真实 JSON。失败不发布；缺少检查或需要审核假设纠正时仍使用原有模型验收。
- 确定性验收明确记录 `gate_kind=deterministic-delivery-v1`、`scope=delivery_format_only`、`scientific_validation=false`。格式通过不等于科学正确，也不与模型复审的能力混称；正确率另由隔离实验的外部盲判评估。已有详细 Plan 的非空 requirements／assumptions／completion_criteria 不因此免审，仍走原模型验收；轻量合同必须保留非空原文和 mandatory acceptance。
- Resume 固定继承源 Run 的 profile 和交付检查，不能借续作切换验收标准；关闭开关不会改变已冻结的续作。旧任务、合同、结果和默认模型均不迁移。当前实验入口只供明确选择，不自动推广到生产 UI。
