from __future__ import annotations

import re
from pathlib import Path

FRONTEND_SRC = Path(__file__).resolve().parents[1] / "front_archive" / "src"


def test_all_rendered_ant_icons_are_imported():
    missing: list[str] = []
    for path in FRONTEND_SRC.rglob("*.tsx"):
        source = path.read_text(encoding="utf-8")
        rendered_icons = set(re.findall(r"<([A-Z][A-Za-z0-9]*Outlined)\b", source))
        if not rendered_icons:
            continue

        imported_icons: set[str] = set()
        import_blocks = re.findall(
            r"import\s*\{([^{}]*)\}\s*from\s*['\"]@ant-design/icons['\"]",
            source,
            flags=re.DOTALL,
        )
        for block in import_blocks:
            for item in block.split(","):
                imported_name = item.strip().split(" as ")[-1].strip()
                if imported_name:
                    imported_icons.add(imported_name)

        for icon_name in sorted(rendered_icons - imported_icons):
            missing.append(f"{path.relative_to(FRONTEND_SRC)}: {icon_name}")

    assert not missing, "Rendered Ant icons missing imports:\n" + "\n".join(missing)
