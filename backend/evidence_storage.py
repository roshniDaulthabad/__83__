"""Evidence storage abstraction (Local FS + Cloudflare R2 / S3) and magic-byte validation."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any, Protocol

try:
    from .operations_repository import NotFoundError, ValidationError
except ImportError:
    from operations_repository import NotFoundError, ValidationError


def validate_evidence_signature(ext: str, raw_bytes: bytes) -> str:
    """Verify file magic bytes match the allowed extension and return the verified MIME type."""
    norm_ext = (ext or "").strip().lower()
    if not raw_bytes:
        raise ValidationError("Evidence file is empty.")

    if norm_ext in (".jpg", ".jpeg"):
        if not raw_bytes.startswith(b"\xff\xd8\xff"):
            raise ValidationError("File content does not match JPEG signature.")
        return "image/jpeg"

    if norm_ext == ".png":
        if not raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValidationError("File content does not match PNG signature.")
        return "image/png"

    if norm_ext == ".webp":
        if len(raw_bytes) < 12 or raw_bytes[:4] != b"RIFF" or raw_bytes[8:12] != b"WEBP":
            raise ValidationError("File content does not match WEBP signature.")
        return "image/webp"

    if norm_ext == ".pdf":
        if not raw_bytes.startswith(b"%PDF-"):
            raise ValidationError("File content does not match PDF signature.")
        return "application/pdf"

    if norm_ext == ".txt":
        if b"\x00" in raw_bytes:
            raise ValidationError("Text evidence file contains invalid binary NUL bytes.")
        try:
            raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValidationError("Text evidence file must be valid UTF-8.") from exc
        return "text/plain; charset=utf-8"

    raise ValidationError(f"Unsupported evidence file extension '{norm_ext}'.")


@dataclass(frozen=True)
class EvidenceObject:
    key: str
    local_path: Path | None = None
    data: bytes | None = None
    provider: str = "local"


class EvidenceStorageBackend(Protocol):
    provider_name: str

    def put_bytes(self, key: str, raw_bytes: bytes, content_type: str) -> str: ...
    def get_object(self, key: str) -> EvidenceObject: ...
    def delete_object(self, key: str) -> bool: ...
    def health_check(self) -> dict[str, Any]: ...


class LocalEvidenceStorage:
    """Local filesystem storage backend for development, tests, and single-host deployments."""

    provider_name = "local"

    def __init__(self, evidence_dir: Path | str) -> None:
        self.evidence_dir = Path(evidence_dir)
        self.evidence_dir.mkdir(parents=True, exist_ok=True)

    def put_bytes(self, key: str, raw_bytes: bytes, content_type: str) -> str:
        safe_key = Path(key).name
        dest_path = self.evidence_dir / safe_key
        dest_path.write_bytes(raw_bytes)
        return safe_key

    def get_object(self, key: str) -> EvidenceObject:
        safe_key = Path(key).name
        file_path = self.evidence_dir / safe_key
        if not file_path.is_file():
            raise NotFoundError("Evidence file missing from storage.")
        return EvidenceObject(key=safe_key, local_path=file_path, provider=self.provider_name)

    def delete_object(self, key: str) -> bool:
        safe_key = Path(key).name
        if not safe_key:
            return False
        file_path = self.evidence_dir / safe_key
        if not file_path.is_file():
            return False
        file_path.unlink()
        return True

    def health_check(self) -> dict[str, Any]:
        exists = self.evidence_dir.is_dir()
        writable = os.access(self.evidence_dir, os.W_OK) if exists else False
        return {
            "provider": "local",
            "status": "HEALTHY" if (exists and writable) else "DEGRADED",
            "directory": str(self.evidence_dir),
            "writable": writable,
        }


class S3CompatibleEvidenceStorage:
    """Cloudflare R2 / S3-compatible object storage backend (lazy-imports boto3)."""

    provider_name = "r2"

    def __init__(
        self,
        bucket: str,
        endpoint_url: str,
        access_key_id: str,
        secret_access_key: str,
        region: str = "auto",
        client: Any | None = None,
    ) -> None:
        if not all([bucket, endpoint_url, access_key_id, secret_access_key]):
            raise RuntimeError(
                "Cloudflare R2 storage requires KAVACH_R2_BUCKET, KAVACH_R2_ENDPOINT, "
                "KAVACH_R2_ACCESS_KEY_ID, and KAVACH_R2_SECRET_ACCESS_KEY."
            )
        self.bucket = bucket
        self.endpoint_url = endpoint_url
        self.region = region or "auto"
        if client is not None:
            self._client = client
        else:
            import boto3  # type: ignore[import-not-found]
            self._client = boto3.client(
                "s3",
                endpoint_url=endpoint_url,
                aws_access_key_id=access_key_id,
                aws_secret_access_key=secret_access_key,
                region_name=self.region,
            )

    def put_bytes(self, key: str, raw_bytes: bytes, content_type: str) -> str:
        safe_key = Path(key).name
        self._client.put_object(
            Bucket=self.bucket,
            Key=safe_key,
            Body=raw_bytes,
            ContentType=content_type,
        )
        return safe_key

    def get_object(self, key: str) -> EvidenceObject:
        safe_key = Path(key).name
        try:
            resp = self._client.get_object(Bucket=self.bucket, Key=safe_key)
            body = resp["Body"].read()
        except Exception as exc:
            raise NotFoundError(f"Evidence object '{safe_key}' unavailable in R2 storage.") from exc
        return EvidenceObject(key=safe_key, data=body, provider=self.provider_name)

    def delete_object(self, key: str) -> bool:
        safe_key = Path(key).name
        if not safe_key:
            return False
        try:
            self._client.delete_object(Bucket=self.bucket, Key=safe_key)
            return True
        except Exception as exc:
            resp = getattr(exc, "response", None)
            err_code = str(resp.get("Error", {}).get("Code", "")) if isinstance(resp, dict) else ""
            if err_code in ("NoSuchKey", "404", "NotFound"):
                return False
            raise

    def health_check(self) -> dict[str, Any]:
        try:
            self._client.head_bucket(Bucket=self.bucket)
            return {"provider": "r2", "status": "HEALTHY", "bucket": self.bucket}
        except Exception as exc:
            return {"provider": "r2", "status": "UNAVAILABLE", "bucket": self.bucket, "error": str(exc)}


def build_evidence_storage(default_dir: Path | str, force_local: bool = False) -> EvidenceStorageBackend:
    """Return configured evidence storage backend (defaults to local FS unless KAVACH_STORAGE_PROVIDER=r2/s3)."""
    if force_local:
        return LocalEvidenceStorage(default_dir)
    provider = os.getenv("KAVACH_STORAGE_PROVIDER", "local").strip().lower()
    if provider in ("r2", "s3"):
        return S3CompatibleEvidenceStorage(
            bucket=os.getenv("KAVACH_R2_BUCKET", "").strip(),
            endpoint_url=os.getenv("KAVACH_R2_ENDPOINT", "").strip(),
            access_key_id=os.getenv("KAVACH_R2_ACCESS_KEY_ID", "").strip(),
            secret_access_key=os.getenv("KAVACH_R2_SECRET_ACCESS_KEY", "").strip(),
            region=os.getenv("KAVACH_R2_REGION", "auto").strip() or "auto",
        )
    return LocalEvidenceStorage(default_dir)
