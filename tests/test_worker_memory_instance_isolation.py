from __future__ import annotations

from backend.services.biolab.worker.worker_memory_service import WorkerMemory


class _Collection:
    def __init__(self):
        self.add_calls = []
        self.query_calls = []

    def add(self, **kwargs):
        self.add_calls.append(kwargs)

    def query(self, **kwargs):
        self.query_calls.append(kwargs)
        return {
            "documents": [["remembered result"]],
            "metadatas": [[{"timestamp": "now", "type": "success"}]],
        }


def _memory() -> tuple[WorkerMemory, _Collection, _Collection]:
    memory = WorkerMemory.__new__(WorkerMemory)
    legacy = _Collection()
    instances = _Collection()
    memory.collection = legacy
    memory.instance_collection = instances
    memory.disabled_reason = None
    return memory, legacy, instances


def test_specialist_memory_writes_to_instance_collection_only():
    memory, legacy, instances = _memory()

    memory.memorize(
        "Robin",
        "/project",
        "successful_execution",
        "result",
        specialist_instance_id="spi_1111111111111111",
        specialist_profile_id="sp_legacy_229",
    )

    assert not legacy.add_calls
    assert len(instances.add_calls) == 1
    metadata = instances.add_calls[0]["metadatas"][0]
    assert metadata["specialist_instance_id"] == "spi_1111111111111111"
    assert metadata["specialist_profile_id"] == "sp_legacy_229"


def test_specialist_recall_filters_by_exact_instance():
    memory, legacy, instances = _memory()

    result = memory.recall(
        "qc",
        "Robin",
        project_path="/project",
        specialist_instance_id="spi_2222222222222222",
        specialist_profile_id="sp_legacy_229",
    )

    assert "remembered result" in result
    assert not legacy.query_calls
    where = instances.query_calls[0]["where"]
    assert {"specialist_instance_id": "spi_2222222222222222"} in where["$and"]


def test_legacy_memory_stays_in_legacy_collection():
    memory, legacy, instances = _memory()

    memory.memorize("Robin", "/project", "successful_execution", "legacy result")
    memory.recall("qc", "Robin", project_path="/project")

    assert len(legacy.add_calls) == 1
    assert len(legacy.query_calls) == 1
    assert not instances.add_calls
    assert not instances.query_calls
