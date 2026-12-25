"""Storage factory selecting S3-compatible or local filesystem backend."""
from __future__ import annotations

from app.config import Settings, get_settings
from app.storage.base import ObjectStorage
from app.storage.local import LocalObjectStorage
from app.storage.s3 import S3CompatibleStorage

_storage_instance: ObjectStorage | None = None


def get_storage(settings: Settings | None = None) -> ObjectStorage:
    global _storage_instance
    if _storage_instance is not None and settings is None:
        return _storage_instance

    cfg = settings or get_settings()
    if cfg.storage_backend.lower() == "s3":
        if not (cfg.s3_bucket and cfg.s3_access_key_id and cfg.s3_secret_access_key):
            raise RuntimeError(
                "STORAGE_BACKEND=s3 requires S3_BUCKET, S3_ACCESS_KEY_ID, and S3_SECRET_ACCESS_KEY"
            )
        inst: ObjectStorage = S3CompatibleStorage(
            bucket=cfg.s3_bucket,
            access_key_id=cfg.s3_access_key_id,
            secret_access_key=cfg.s3_secret_access_key,
            endpoint_url=cfg.s3_endpoint_url or None,
            region=cfg.s3_region,
            public_base_url=cfg.s3_public_base_url,
        )
    else:
        inst = LocalObjectStorage(cfg.resolve_path(cfg.local_storage_dir))

    if settings is None:
        _storage_instance = inst
    return inst


def reset_storage() -> None:
    global _storage_instance
    _storage_instance = None
