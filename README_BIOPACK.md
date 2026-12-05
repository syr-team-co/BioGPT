# `.biopack` 说明

`.biopack` 是当前项目的**单文件分享格式**。

目标很直接：

- 发出者只分享一个文件
- 接收者只上传一个文件
- 原始数据和 `MetaText` 一起走
- 导入后 AI 直接可读 `MetaText`

---

## 适用场景

当用户想分享**一个数据文件**，并希望同时带上：

- 原始 payload
- `MetaText`
- 结构化 metadata

就应该导出 `.biopack`，而不是只发裸文件。

---

## 文件结构

`.biopack` 本质上是一个 zip 容器，内部结构如下：

```text
example.biopack
  manifest.json
  data/
    original_filename.ext
  meta/
    metatext.md
    metadata.json
```

---

## 核心文件

### 1. `manifest.json`

机器读取的总清单。

第一版结构：

```json
{
  "format": "biopack",
  "version": 1,
  "pack_id": "pack_<uuid>",
  "created_at": "2026-03-10T12:00:00+00:00",
  "source": {
    "app": "syrBioGPT",
    "export_type": "single_file"
  },
  "payload": {
    "object_id": "file_1",
    "original_filename": "example.tsv",
    "stored_path": "data/example.tsv",
    "mime_type": "text/tab-separated-values",
    "size_bytes": 12345,
    "sha256": "<sha256>"
  },
  "meta": {
    "metatext_path": "meta/metatext.md",
    "metadata_path": "meta/metadata.json"
  }
}
```

### 2. `meta/metatext.md`

给人和 AI 直接读的说明文本。

### 3. `meta/metadata.json`

给程序读的结构化信息。

### 4. `data/<filename>`

原始数据文件本体，保留原始文件名和扩展名。

---

## 导出流程

### 前端入口

当前支持：

- `FileManager -> Export Share Pack`
- 文件树节点右键/菜单中的 `Export Share Pack`

### 后端接口

```http
POST /api/files/share_pack/export
```

请求可以用：

```json
{
  "project_path": "/mnt/f/BIOGPT/syrBioGPT/files/Bladder",
  "path": "/mnt/f/BIOGPT/syrBioGPT/files/Bladder/TD10mm_qc_metrics.tsv"
}
```

或：

```json
{
  "project_path": "/mnt/f/BIOGPT/syrBioGPT/files/Bladder",
  "file_id": 12
}
```

返回：

- 可下载的 `.biopack` 文件流

### 导出前约束

当前建议：

- 文件必须已有 `MetaText`
- 如果没有 `MetaText`，应先生成，再导出

---

## 导入流程

### 前端入口

当前支持两种方式：

1. 普通上传入口直接上传 `.biopack`
2. `Inspect Pack` 先检查，再导入

### 后端接口

显式导入：

```http
POST /api/files/share_pack/import
```

检查：

```http
POST /api/files/share_pack/inspect
```

普通上传：

```http
POST /api/files/upload
```

如果上传文件名以 `.biopack` 结尾，后端会自动识别并按 share pack 导入。

---

## 冲突模式

导入时支持：

### `rename`

默认模式。

如果 `imports/<original_filename>` 已存在且内容不同：

- 自动生成新文件名

### `fail`

如果目标文件名已存在且内容不同：

- 直接拒绝导入

### `overwrite`

如果目标文件名已存在且内容不同：

- 覆盖 `imports/<original_filename>`

---

## 重复 payload 规则

如果目标项目中已经存在相同 `sha256` 的文件：

- 不重复写入 payload
- 直接复用已有内容

这时前端会显示：

- `Existing Payload Reused`

---

## 导入后会发生什么

导入成功后：

1. 原始文件恢复到：

```text
<project>/imports/<filename>
```

2. 当前项目的 `file_index.json` 会注册新文件
3. `MetaText` 会立即写入
4. AI 继续走正常链路：

```text
file -> latest meta_text
```

也就是说：

- 不需要重新点 `Update Meta`
- `BioLab` / `AIChat` 可以直接读取导入的 `MetaText`

---

## 安全校验

导入时会检查：

1. zip 格式是否合法
2. `manifest.json` 是否存在
3. `format/version` 是否支持
4. `payload` 是否存在
5. `meta/metatext.md` 是否存在
6. `meta/metadata.json` 是否存在
7. payload `sha256` 是否匹配
8. 是否存在 path traversal (`..`)
9. 是否存在 symlink
10. 总包大小是否超过限制

---

## 当前 UI 能力

### FileManager

当前已支持：

- `Export Share Pack`
- `Inspect Pack`
- 上传时自动识别 `.biopack`
- 导入模式选择：
  - `rename`
  - `fail`
  - `overwrite`
- 文件树显示：
  - `Share Pack` 标签
  - 专门图标
- 预览页显示：
  - 导入摘要
  - Share Pack 详情

### BioLab

当前已支持：

- `Dr.Bio get_meta_text` 中带入 Share Pack 来源摘要
- `PROJECT MAP` 高亮 Share Pack 文件
- `Allocator` 避免对已导入 MetaText 的 Share Pack 文件重复规划 `Update Meta`
- `Worker` 输入文件上下文会带 Share Pack 来源
- 任务卡 `Inputs / Outputs`、`Run Artifacts`、`Artifact Preview` 显示 Share Pack 标签与来源详情

---

## 与当前系统的关系

`.biopack` 没有单独重做一套索引系统。

它直接复用当前文件元数据主链：

- `.biolab/file_index.json`
- `backend/services/files/file_meta_registry_service.py`

所以导入后：

- 系统仍然使用原有的 `file -> latest meta_text` 逻辑
- 只是 `MetaText` 的来源变成了 `imported_biopack`

---

## 当前边界

当前 `.biopack` 是**单文件分享格式**，不是整个项目打包格式。

适合：

- 一个数据文件 + 它的 `MetaText`

不适合：

- 整个项目目录
- 多文件层级对象树
- 完整 workflow/run/history 迁移

---

## 一句话总结

发出者分享的是一个 `.biopack` 文件。  
接收者上传的也是这个 `.biopack` 文件。  
系统会自动恢复原始文件与 `MetaText`，并让 AI 继续按正常文件上下文使用它。

