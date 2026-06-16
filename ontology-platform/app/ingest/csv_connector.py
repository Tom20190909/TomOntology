from __future__ import annotations

import csv
import hashlib
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.config import settings

MAX_BATCH_KEY_LENGTH = 128
BATCH_DIGEST_LENGTH = 16
MAX_CSV_BYTES = 10 * 1024 * 1024
MAX_CSV_ROWS = 10_000


class CsvPullResult(BaseModel):
    batch_key: str
    rows: list[dict[str, Any]]
    provenance: dict[str, Any]


def pull_csv_source(source_key: str, config: dict[str, Any]) -> CsvPullResult:
    root, path = _resolve_csv_path(config)
    relative_path = path.relative_to(root)

    content = path.read_bytes()
    if len(content) > MAX_CSV_BYTES:
        raise ValueError("csv source file exceeds max size")
    digest = hashlib.sha256(source_key.encode() + b"\0" + content).hexdigest()[:BATCH_DIGEST_LENGTH]
    text = content.decode("utf-8-sig")
    rows = list(csv.DictReader(text.splitlines()))
    if not rows:
        raise ValueError("csv source produced no rows")
    if len(rows) > MAX_CSV_ROWS:
        raise ValueError("csv source produced too many rows")

    return CsvPullResult(
        batch_key=_batch_key(source_key, digest),
        rows=[dict(row) for row in rows],
        provenance={
            "connector": "csv",
            "path": str(relative_path),
            "sha256": hashlib.sha256(content).hexdigest(),
        },
    )


def _batch_key(source_key: str, digest: str) -> str:
    prefix_length = MAX_BATCH_KEY_LENGTH - len(digest) - 1
    return f"{source_key[:prefix_length]}:{digest}"


def _resolve_csv_path(config: dict[str, Any]) -> tuple[Path, Path]:
    path_value = config.get("path")
    root_value = settings.csv_landing_root
    if not root_value:
        raise ValueError("CSV_LANDING_ROOT must be configured")
    if not isinstance(path_value, str) or not path_value:
        raise ValueError("csv source config requires path")

    root = Path(root_value).resolve(strict=True)
    path = Path(path_value)
    if path.is_absolute():
        raise ValueError("csv source path must be relative to CSV_LANDING_ROOT")
    path = root / path
    try:
        resolved = path.resolve(strict=True)
    except FileNotFoundError:
        raise FileNotFoundError(path_value) from None

    if resolved.suffix.lower() != ".csv":
        raise ValueError("csv source path must end with .csv")
    if resolved.is_symlink() or not resolved.is_file():
        raise ValueError("csv source path must be a regular file")
    if not resolved.is_relative_to(root):
        raise PermissionError("csv source path must stay within configured root")
    return root, resolved
