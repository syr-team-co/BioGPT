# Maintenance Scripts

These scripts are manual maintenance utilities and are **not** part of the runtime request path.

## Scripts

- `clean_meta.py`: delete historical `meta_texts` versions and keep only the latest one per `file_id`.
- `clean_project.py`: clear `project_plans` and `project_timeline`.
- `memory_monitoring_DrBIO.py`: inspect Chroma collection `dr_bio_memory`.
- `memory_monitoring_worker.py`: inspect Chroma collection `worker_experiences`.

## Run

From project root:

```bash
python scripts/maintenance/clean_meta.py
python scripts/maintenance/clean_project.py
python scripts/maintenance/memory_monitoring_DrBIO.py
python scripts/maintenance/memory_monitoring_worker.py
```

## Safety

- `clean_meta.py` and `clean_project.py` modify production data.
- Execute only after confirming DB target and making backups.
