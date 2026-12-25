"""S3-compatible object storage adapter (Cloudflare R2, AWS S3, Backblaze B2, MinIO)."""
from __future__ import annotations

from pathlib import Path

from app.storage.base import ObjectStorage


class S3CompatibleStorage(ObjectStorage):
    def __init__(
        self,
        bucket: str,
        access_key_id: str,
        secret_access_key: str,
        endpoint_url: str | None = None,
        region: str = "auto",
        public_base_url: str = "",
    ) -> None:
        import boto3
        from botocore.config import Config

        self.bucket = bucket
        self.public_base_url = public_base_url.rstrip("/")
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint_url or None,
            region_name=region or "auto",
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            config=Config(signature_version="s3v4"),
        )

    def _clean(self, key: str) -> str:
        return key.lstrip("/").replace("\\", "/")

    def put_file(self, local_path: Path, key: str, content_type: str = "application/octet-stream") -> str:
        clean = self._clean(key)
        self._client.upload_file(
            str(local_path),
            self.bucket,
            clean,
            ExtraArgs={"ContentType": content_type},
        )
        return clean

    def put_bytes(self, data: bytes, key: str, content_type: str = "application/octet-stream") -> str:
        clean = self._clean(key)
        self._client.put_object(
            Bucket=self.bucket,
            Key=clean,
            Body=data,
            ContentType=content_type,
        )
        return clean

    def get_to_path(self, key: str, dest_path: Path) -> Path:
        clean = self._clean(key)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        self._client.download_file(self.bucket, clean, str(dest_path))
        return dest_path

    def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        clean = self._clean(key)
        try:
            self._client.head_object(Bucket=self.bucket, Key=clean)
            return True
        except ClientError:
            return False

    def get_url(self, key: str) -> str:
        clean = self._clean(key)
        if self.public_base_url:
            return f"{self.public_base_url}/{clean}"
        return self._client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket, "Key": clean},
            ExpiresIn=3600,
        )

    def delete(self, key: str) -> None:
        clean = self._clean(key)
        self._client.delete_object(Bucket=self.bucket, Key=clean)
