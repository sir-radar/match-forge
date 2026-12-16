from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from football.storage.hashing import sha256_file, sha256_file_digest


def test_sha256_file_empty_and_multichunk(tmp_path: Path) -> None:
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    assert sha256_file(empty) == (hashlib.sha256(b"").hexdigest(), 0)
    assert sha256_file_digest(empty) == hashlib.sha256(b"").hexdigest()

    payload = b"matchforge-stream-chunk-" * 50_000  # > 1.1 MiB (> default 1 MiB chunk)
    large = tmp_path / "large.bin"
    large.write_bytes(payload)
    expected = hashlib.sha256(payload).hexdigest()
    assert sha256_file(large) == (expected, len(payload))
    assert sha256_file(large, chunk_size=1024) == (expected, len(payload))
    assert sha256_file_digest(large, chunk_size=4096) == expected


def test_sha256_file_errors_on_missing_directory_and_bad_chunk_size(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="chunk_size"):
        sha256_file(tmp_path / "any.bin", chunk_size=0)
    with pytest.raises(FileNotFoundError):
        sha256_file(tmp_path / "missing.bin")
    with pytest.raises(IsADirectoryError):
        sha256_file(tmp_path)
