from __future__ import annotations

import hashlib
from pathlib import Path

_DEFAULT_CHUNK_SIZE = 1024 * 1024


def sha256_file(path: Path, *, chunk_size: int = _DEFAULT_CHUNK_SIZE) -> tuple[str, int]:
    """Stream a file in chunks and return ``(hex_digest, byte_size)``."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def sha256_file_digest(path: Path, *, chunk_size: int = _DEFAULT_CHUNK_SIZE) -> str:
    """Stream a file in chunks and return its lowercase SHA-256 hex digest."""
    digest, _ = sha256_file(path, chunk_size=chunk_size)
    return digest
