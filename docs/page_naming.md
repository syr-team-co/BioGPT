# 页面命名

| 原页面 | 完整名称 | 导航简称 | 新入口 | 兼容旧入口 |
| --- | --- | --- | --- | --- |
| Project / Project Workspace | Research Workspace | Workerspace | `/workerspace` | `/projects`、`/biolab`、`/` |
| AI Chat | Task Studio | Studio | `/studio` | `/chat` |

`workerspace` 为约定简称，保持这个拼写。页面标题和提示使用完整名称；导航使用简称。
旧入口自动跳转，保留查询参数与锚点。浏览器标签显示当前页面完整名称。

这是页面/产品模块命名调整，不是引擎迁移：Project 仍是项目数据实体，Specialist Chat
仍是 Research Workspace 内的专家对话，Task Studio 对应原独立 AI Chat 页面。
后台 API、存储目录、Session ID、聊天历史、本地存储键及引擎名称不变。
前端内部 `ProjectWorkspace`、`Chat` 组件路径保留，避免无关的大范围重命名。
Research Workspace 切到其他页面时仍保持挂载，不中断其现有订阅和执行状态。
