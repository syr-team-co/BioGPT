from __future__ import annotations

from pathlib import Path


def test_scientific_navigator_is_not_registered():
    from app import app

    rules = {rule.rule for rule in app.url_map.iter_rules()}
    assert not any(rule.startswith("/api/biolab/sci-navi") for rule in rules)


def test_scientific_navigator_frontend_entry_is_removed():
    root = Path(__file__).resolve().parents[1]
    source = (root / "front_archive/src/pages/BioLab/index.tsx").read_text(encoding="utf-8")
    assert "Scientific Navigator" not in source
    assert "SciNaviChatWindow" not in source
    assert not (root / "front_archive/src/pages/BioLab/components/ScientificNavigatorPanel.tsx").exists()


def test_task_capability_preflight_remains_a_generic_service():
    from backend.services.biolab import task_capability_service

    assert callable(task_capability_service.preflight_task_card_capabilities)
