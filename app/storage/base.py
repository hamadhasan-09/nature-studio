"""Object storage abstraction (Local FS or S3/R2/B2/MinIO)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path


class ObjectStorage(ABC):
    """Unified interface for storing photos, audio, videos, thumbnails, and export ZIPs."""

    @abstractmethod
    def put_file(self, local_path: Path, key: str, content_type: str = "application/octet-stream") -> str:
        """Upload a local file to object storage and return the normalized key."""

    @abstractmethod
    def put_bytes(self, data: bytes, key: str, content_type: str = "application/octet-stream") -> str:
        """Upload raw bytes to object storage and return the normalized key."""

    @abstractmethod
    def get_to_path(self, key: str, dest_path: Path) -> Path:
        """Download an object to a local path and return that path."""

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Return True if the key exists in object storage."""

    @abstractmethod
    def get_url(self, key: str) -> str:
        """Return a dashboard-accessible URL for the stored object."""

    @abstractmethod
    def delete(self, key: str) -> None:
        """Delete object if present."""
