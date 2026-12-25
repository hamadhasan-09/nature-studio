"""Local filesystem implementation of ObjectStorage for zero-credential MVP runs."""
from __future__ import annotations

import shutil
from pathlib import Path

from app.storage.base import ObjectStorage
from app.media.atomic_files import atomic_output


class LocalObjectStorage(ObjectStorage):
    def __init__(self, root_dir: Path, url_prefix: str = "/api/v1/storage") -> None:
        self.root_dir = root_dir.resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.url_prefix = url_prefix.rstrip("/")

    def _safe_path(self, key: str) -> Path:
        normalized = key.lstrip("/").replace("\\", "/")
        if ".." in Path(normalized).parts:
            raise ValueError(f"Unsafe storage key: {key}")
        target = (self.root_dir / normalized).resolve()
        if self.root_dir not in target.parents and target != self.root_dir:
            raise ValueError(f"Storage key escapes root directory: {key}")
        return target

    def resolve_local_path(self, key: str) -> Path:
        return self._safe_path(key)

    def put_file(self, local_path: Path, key: str, content_type: str = "application/octet-stream") -> str:
        target = self._safe_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        if local_path.resolve() != target:
            with atomic_output(target) as temporary:
                shutil.copy2(local_path, temporary)
        return key.lstrip("/").replace("\\", "/")

    def put_bytes(self, data: bytes, key: str, content_type: str = "application/octet-stream") -> str:
        target = self._safe_path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        with atomic_output(target) as temporary:
            temporary.write_bytes(data)
        return key.lstrip("/").replace("\\", "/")

    def get_to_path(self, key: str, dest_path: Path) -> Path:
        src = self._safe_path(key)
        if not src.exists():
            raise FileNotFoundError(f"Object not found in local storage: {key}")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if src != dest_path.resolve():
            shutil.copy2(src, dest_path)
        return dest_path

    def exists(self, key: str) -> bool:
        return self._safe_path(key).exists()

    def get_url(self, key: str) -> str:
        clean = key.lstrip("/").replace("\\", "/")
        return f"{self.url_prefix}/{clean}"

    def delete(self, key: str) -> None:
        target = self._safe_path(key)
        if target.exists():
            target.unlink()
