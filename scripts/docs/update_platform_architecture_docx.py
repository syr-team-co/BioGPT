from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.text.paragraph import Paragraph


def replace_text(paragraph: Paragraph, text: str) -> None:
    if paragraph.runs:
        paragraph.runs[0].text = text
        for run in paragraph.runs[1:]:
            run.text = ""
    else:
        paragraph.add_run(text)


def replace_prefix(document: Document, prefix: str, text: str) -> None:
    match = next(
        (paragraph for paragraph in document.paragraphs if paragraph.text.startswith(prefix)),
        None,
    )
    if match is None:
        raise RuntimeError(f"Paragraph not found: {prefix}")
    replace_text(match, text)


def insert_after(paragraph: Paragraph, text: str, style: str) -> Paragraph:
    element = OxmlElement("w:p")
    paragraph._p.addnext(element)
    inserted = Paragraph(element, paragraph._parent)
    inserted.style = style
    inserted.add_run(text)
    return inserted


def set_cell(cell, text: str) -> None:
    paragraph = cell.paragraphs[0]
    replace_text(paragraph, text)
    for extra in cell.paragraphs[1:]:
        replace_text(extra, "")


def main() -> int:
    target = Path(sys.argv[1]).resolve()
    if not target.is_file():
        raise FileNotFoundError(target)
    document = Document(target)

    replace_prefix(
        document,
        "文档状态：",
        "文档状态：架构与实现基线 v1.3（Project Service 与 Specialist Package System V1 已闭环）",
    )
    replace_prefix(
        document,
        "形成日期：",
        "形成日期：2026-08-07　｜　最新更新：2026-08-11",
    )
    replace_prefix(
        document,
        "Specialist Studio V1 已建立统一产品入口",
        "Specialist Studio V1 已建立统一产品入口：浏览可复用 Profile、创建 Project Specialist Instance、启动托管 Runtime，并直接管理 Package Manifest、不可变 Environment Version、父版本链与显式回滚。原 Worker Center 仅保留为独立兼容工作区。",
    )
    replace_prefix(
        document,
        "Specialist Studio 已作为统一产品入口承接原 Worker Center",
        "Specialist Studio 已作为统一产品入口承接原 Worker Center：支持 Profile 浏览、项目实例创建、托管 Runtime 启动、Package Manifest 编辑、精确 Lock、不可变 Environment Version、版本历史和显式切换/回滚。旧 Package/Profile Builder 降为兼容入口，不再承担项目包版本主流程。",
    )
    replace_prefix(
        document,
        "结论：核心底层模块已经形成可运行的 V1 纵向链路",
        "结论：核心底层模块已经形成可运行的 V1 纵向链路；Project Service/Workspace V2 与 Specialist Package System V1 已补齐。当前版本具备项目级 Manifest/Lock、不可变环境版本、镜像晋升、升级与回滚闭环，但可信学习、跨机器 Registry 和多 Runtime Backend 仍属于后续阶段。下面状态以 new_big_project 分支 2026-08-11 的代码和验收结果为准。",
    )
    replace_prefix(
        document,
        "完成 Specialist Package System：",
        "深化 Specialist Package System：补充完整 transitive SBOM、镜像 digest/签名、构建健康检查、跨机器 Registry 与隔离 Evaluator；本地 Manifest/Lock、Environment Version、升级和回滚 V1 已完成。",
    )

    if not any(
        paragraph.text == "4.3.1 Package System V1 当前实现"
        for paragraph in document.paragraphs
    ):
        version_rule = next(
            paragraph
            for paragraph in document.paragraphs
            if paragraph.text.startswith("版本规则  每个 Project Specialist Instance")
        )
        cursor = insert_after(
            version_rule,
            "4.3.1 Package System V1 当前实现",
            "Heading 3",
        )
        cursor = insert_after(
            cursor,
            "V1 已将包管理从可变 Worker 记录升级为 Project Specialist Instance 自己的版本闭环：Manifest 表达直接依赖意图，Lock 保存精确运行时证据，Environment Version 将 Manifest、Lock、父版本和 Docker 镜像引用编译为内容寻址的 env_<hash>。",
            "Normal",
        )
        for bullet in (
            "Manifest 采用 expected_revision 乐观并发；过期编辑返回 409，不能覆盖较新的依赖意图。",
            "Environment Version 目录只创建一次，保存 environment.json、package-manifest.json 与 package-lock.json；升级产生 parent 链，回滚只切换绑定。",
            "Project Specialist Instance 以 package_environment_version_id 和 environment_binding_version 保存当前选择；旧 environment_version_id 继续同步 Docker image ref，保证成熟 Runtime 兼容。",
            "Worker Snapshot 与 runtime-dependency image promotion 已接入同一环境版本链；缺少精确旧包证据时保留兼容镜像指针并显式返回迁移警告。",
            "Specialist Studio 提供实例选择、Manifest 编辑、观测包查看、版本创建、Lock 摘要和 Switch / rollback；Legacy Profile Builder 已隔离为兼容页。",
        ):
            cursor = insert_after(cursor, bullet, "List Bullet")
        insert_after(
            cursor,
            "当前 API：GET /packages；PUT /packages/manifest；POST /environments；POST /environments/<env_id>/activate。环境版本及绑定始终按 project_path 与 instance_id 隔离。",
            "Normal",
        )

    status_table = document.tables[17]
    set_cell(status_table.rows[1].cells[1], "V1 闭环完成")
    set_cell(
        status_table.rows[1].cells[2],
        "Profile、项目实例、稳定 instanceId、独立 Docker、Runtime 兼容桥、Manifest/Lock、内容寻址 Environment Version、镜像晋升、显式升级回滚与 Specialist Studio",
    )
    set_cell(
        status_table.rows[1].cells[3],
        "完整 transitive SBOM、镜像 digest/签名、跨机器 Registry、构建健康证明与隔离 Evaluator",
    )
    set_cell(status_table.rows[7].cells[1], "V2 完成")
    set_cell(
        status_table.rows[7].cells[2],
        "稳定 projectId、原子版本化项目元数据、Project Workspace 聚合、Task Proposal 确认/拒绝、Observer/Session/Runtime/Specialist 项目隔离",
    )
    set_cell(
        status_table.rows[7].cells[3],
        "真实 RBAC、项目列表/归档/模板、跨机器迁移与第二个 Domain Pack 验证",
    )

    frontend_table = document.tables[18]
    set_cell(frontend_table.rows[4].cells[1], "V1 已更新")
    set_cell(
        frontend_table.rows[4].cells[2],
        "主路由 /specialists；可读取 Profile、创建项目实例、启动 Runtime，并管理 Package Manifest、不可变环境版本、版本历史和显式回滚。",
    )
    set_cell(frontend_table.rows[5].cells[1], "V1 闭环完成")
    set_cell(
        frontend_table.rows[5].cells[2],
        "Package environments 是项目包主入口；支持 exact Lock、env_<hash>、父版本、绑定版本和 Switch / rollback。原 Package Manager 仅保留为 Legacy Profile Builder。",
    )

    document.core_properties.version = "1.3"
    temporary = target.with_name(f".{target.stem}.{uuid.uuid4().hex}.tmp.docx")
    try:
        document.save(temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
