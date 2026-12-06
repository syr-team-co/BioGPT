import json
import os
from collections import Counter
from pathlib import Path
from typing import Any


def get_directory_tree_latest_mtime(directory_path: str) -> float:
    latest = 0.0
    try:
        latest = max(latest, os.path.getmtime(directory_path))
    except Exception:
        return 0.0

    for root, dirs, files in os.walk(directory_path):
        for name in dirs:
            path = os.path.join(root, name)
            try:
                latest = max(latest, os.path.getmtime(path))
            except Exception:
                pass
        for name in files:
            path = os.path.join(root, name)
            try:
                latest = max(latest, os.path.getmtime(path))
            except Exception:
                pass
    return latest
