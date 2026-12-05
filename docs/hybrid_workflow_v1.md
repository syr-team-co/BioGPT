# Hybrid Workflow Runtime v1

## Overview
This API adds a hybrid orchestration layer for BioLab:
- DAG for compute node dependencies.
- State machine for run lifecycle and approval gates.

Base path: `/api/workflows`

## Endpoints

### 1) Create run
`POST /api/workflows/runs`

Request:
```json
{
  "project_path": "/mnt/f/BIOGPT/syrBioGPT/files/Bladder",
  "definition_name": "per-sample-qc",
  "definition_version": "v20260223",
  "plan": {
    "nodes": [
      {"id": "qc_sample1", "label": "QC sample1"},
      {"id": "pi_gate", "label": "PI approve sample2", "node_type": "approval_gate", "dependencies": ["qc_sample1"]},
      {"id": "qc_sample2", "label": "QC sample2", "dependencies": ["pi_gate"]}
    ]
  }
}
```

### 2) Start run
`POST /api/workflows/runs/{run_id}/start`

### 3) Pause / Resume / Cancel run
- `POST /api/workflows/runs/{run_id}/pause`
- `POST /api/workflows/runs/{run_id}/resume`
- `POST /api/workflows/runs/{run_id}/cancel`

### 4) Approve gate
`POST /api/workflows/runs/{run_id}/approve`

Request:
```json
{
  "node_id": "pi_gate",
  "decision": "APPROVE",
  "assignee": "pi_user",
  "comment": "continue"
}
```

`decision` supports `APPROVE` or `REJECT`.

### 5) Update node state (worker callback)
`POST /api/workflows/runs/{run_id}/nodes/{node_id}/state`

Request:
```json
{
  "state": "SUCCEEDED",
  "worker_id": "python_scanpy_1",
  "outputs": [
    {"path": "outputs/qc/sample1_qc_metrics.tsv", "media_type": "text/tab-separated-values"},
    {"path": "outputs/qc/sample1_qc_plots.png", "media_type": "image/png"}
  ]
}
```

### 6) Query run graph
`GET /api/workflows/runs/{run_id}/graph`

Returns run state + node states + edges for DAG visualization.

### 7) Query artifacts
`GET /api/workflows/runs/{run_id}/artifacts`

Optional query:
- `node_id`: only artifacts from one node.

### 8) Query events
`GET /api/workflows/runs/{run_id}/events`

Optional query:
- `after_id`: incremental pull.
- `limit`: max number of events (default 200, max 1000).

## Notes
- Existing `allocator/worker` routes remain unchanged.
- This v1 is additive and can be adopted incrementally.
