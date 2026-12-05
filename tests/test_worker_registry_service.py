from __future__ import annotations

from backend.services.biolab.worker import worker_registry_service


def test_get_worker_record_falls_back_to_index_summary(monkeypatch, tmp_path):
    monkeypatch.setattr(worker_registry_service, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(
        worker_registry_service,
        "_ensure_seeded_from_legacy_db",
        lambda: None,
    )
    worker_registry_service._save_index(
        {
            "next_worker_id": 222,
            "workers": [
                {
                    "id": 221,
                    "worker_name": "Smoke Specialist",
                    "worker_type": "Python",
                    "persona_prompt": "Run deterministic smoke checks.",
                    "is_saved": True,
                    "docker_image_id": None,
                }
            ],
        }
    )

    worker = worker_registry_service.get_worker_record(221)

    assert worker is not None
    assert worker.id == 221
    assert worker.worker_name == "Smoke Specialist"
    assert not (tmp_path / "instance" / "biolab_registry" / "workers" / "221" / "worker.json").exists()
