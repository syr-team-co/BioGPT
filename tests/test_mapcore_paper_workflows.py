"""Optional local data regression. BIOGPT_PAPERLAB_INPUTS points at the PaperLab_1212_* parent.

Each case copies a public table (or just the sample header) to an isolated SQLite project.
Four MapCore cards: normalize -> [frequency by unit, independent ID audit] -> reconcile.
No LLM, scientific validation, external DB, network, or writes to existing project folders.
"""
import csv
import gzip
import json
import os
from collections import Counter
from pathlib import Path

import pytest
from test_mapcore_multi_card_lifecycle import (
    commands, launch, project, publish_value, queue, store,
)
from backend.services.mapcore.views import project_flow

SOURCE = os.environ.get("BIOGPT_PAPERLAB_INPUTS")
pytestmark = pytest.mark.skipif(not SOURCE, reason="Local PaperLab public inputs not configured")
CASES = [
    # folder, file, ID, grouping column, rows, unique units, groups, known frequency
    ("01_VisualCortex", "qc.csv", "sample_title", "pass_qc", 1809, 1809, 2, {"1": 1749}),
    ("02_Pancreas", "classification_reference.csv", "cell_id", "donor", 8569, 8569, 4, {"human3": 3605}),
    ("03_TimeCourse", "GSE75748_sc_time_course_ec.csv.gz", "", "hour", 758, 758, 6, {"00": 92, "96": 188}),
    ("04_CortexCA1", "atlas_reference.csv", "cell_id", "broad", 3005, 3005, 7, {"interneurons": 290}),
    ("05_DonorAtlas", "GSE85241_cellsystems_dataset_4donors_updated.csv.gz", "", "prefix", 3072, 3072, 4, {"D28": 768}),
    ("06_Trial", "colon.csv", "id", "rx", 1858, 929, 3, {"Lev": 310, "Lev+5FU": 304, "Obs": 315}),
    ("07_SpatialDLPFC", "layer_reference.csv", "", "layer_guess_reordered", 3639, 3639, 8, {"": 28, "Layer3": 989}),
    ("08_Islets", "metadata.csv", "cell_id", "donor", 1600, 1600, 18, {"Non T2D 1": 77}),
    ("09_Airway", "reference_316.csv", "Gene", "Ln[Fold Change]", 316, 316, 2, {"positive": 99}),
    ("10_Penguins", "penguins.csv", "rownames", "species", 344, 344, 3, {"Adelie": 152}),
]


def project_units(path, identifier, grouping):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        if grouping in ("hour", "prefix"):
            header = next(csv.reader(stream, delimiter="," if grouping == "hour" else "\t"))
            if grouping == "hour":
                assert header[0] == ""
                return [[v, v.split("h")[0].split(".")[1]] for v in header[1:]]
            return [[v, v.split("-")[0]] for v in header]
        rows = []
        for record in csv.DictReader(stream):
            group = record[grouping]
            if grouping == "Ln[Fold Change]":
                group = "positive" if float(group) > 0 else "nonpositive"
            rows.append([record[identifier], group])
        return rows


@pytest.mark.parametrize("case", CASES, ids=[case[0] for case in CASES])
def test_four_card_public_input(project, case):
    name, filename, identifier, grouping, rows, units, groups, expected = case
    source = Path(SOURCE) / ("PaperLab_1212_" + name) / "inputs" / filename
    root = Path(project.project_path)
    raw = root / "raw/input.csv"
    if source.suffix == ".gz":
        with gzip.open(source, "rb") as archive:
            raw.write_bytes(archive.readline())
    else:
        raw.write_bytes(source.read_bytes())

    def stage(key, paths, compute):
        output = f"tables/{key}.json"
        run = queue(project, key, paths, output=output)
        contract = launch(project, run)
        pinned = {ref["path"]: root / ref["path"] for ref in contract["input_refs"]}
        if key == "normalize":
            assert [ref["input"] for ref in contract["raw_inputs"]] == ["raw/input.csv"]
            pinned["raw/input.csv"] = raw
        else:
            assert not contract["raw_inputs"]
            assert all(ref["producer_execution_run_id"] for ref in contract["input_refs"])
        assert set(pinned) == set(paths)
        result = compute(*(pinned[path] for path in paths))
        return publish_value(project, run, contract, output, json.dumps(result, sort_keys=True))

    def read(path):
        return json.loads(path.read_text(encoding="utf-8"))

    def by_group(path):
        pairs = read(path)
        unique = dict(pairs)
        assert all(unit and unique[unit] == category for unit, category in pairs)
        return Counter(unique.values())

    def audit(path):
        pairs = read(path)
        return {"rows": len(pairs), "units": len({unit for unit, _ in pairs})}

    def reconcile(counts_path, audit_path):
        counts, stats = read(counts_path), read(audit_path)
        assert sum(counts.values()) == stats["units"]
        return {**stats, "counts": counts}

    normalized = stage("normalize", ["raw/input.csv"], lambda path: project_units(path, identifier, grouping))
    branch_a = stage("frequency", [normalized], by_group)
    branch_b = stage("audit", [normalized], audit)
    final = stage("reconcile", [branch_a, branch_b], reconcile)
    result = read(root / final)
    assert (result["rows"], result["units"], len(result["counts"])) == (rows, units, groups)
    assert expected.items() <= result["counts"].items()
    canvas = project_flow(project)
    assert [node["action_status"] for node in canvas["nodes"]] == ["completed"] * 4
    assert len(canvas["edges"]) == 4
