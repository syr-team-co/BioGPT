from __future__ import annotations

import asyncio
import sys

from backend.services.metadata.metadata_ai_service import extract_metadata_from_text_sync as ai_extract
from backend.services.metadata.syropener import generate_data_text


def _build_data_text(file_path: str) -> dict:
    return generate_data_text(file_path, max_chars=12000, sample_lines=200, seed=42)


async def extract_metadata_text(file_path: str) -> str:
    data_text_dict = _build_data_text(file_path)
    return ai_extract(data_text_dict)


def extract_metadata_text_sync(file_path: str) -> str:
    return asyncio.run(extract_metadata_text(file_path))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python scripts/legacy/syrai.py <file_or_directory_path>")
        raise SystemExit(1)
    print(extract_metadata_text_sync(sys.argv[1]))
