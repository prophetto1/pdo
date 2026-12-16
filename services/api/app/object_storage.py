"""Object storage adapter for upload and archive blobs.

Canonical product state belongs in Postgres. This module is only for blob-like
artifacts such as uploaded attachments and generated export archives.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import mimetypes
import os
from pathlib import Path
import re
from typing import Any

PRESIGN_EXPIRES_SECONDS = 30 * 60
PRODUCTION_FLY_APP = "pdo-leg10bench-api"
PRODUCTION_R2_BUCKET = "kai-chattr-prod"
PRODUCTION_R2_PREFIX = "pdo/prod"
_OBJECT_KEY_SAFE = re.compile(r"[^a-zA-Z0-9._-]+")


class ObjectStorageConfigError(RuntimeError):
    """Raised when object storage is enabled without a complete configuration."""


@dataclass(frozen=True)
class StoredObject:
    filename: str
    key: str
    url: str
    content_type: str


@dataclass(frozen=True)
class LoadedObject:
    content: bytes
    content_type: str


@dataclass(frozen=True)
class StoredObjectStat:
    byte_size: int
    checksum_sha256: str | None


@dataclass(frozen=True)
class UploadTarget:
    url: str
    method: str
    headers: dict[str, str]
    kind: str


def _safe_prefix(value: str | None) -> str:
    return (value or "").strip().strip("/")


def _content_type(filename: str, fallback: str = "application/octet-stream") -> str:
    return mimetypes.guess_type(filename)[0] or fallback


def safe_object_filename(filename: str) -> str:
    cleaned = _OBJECT_KEY_SAFE.sub("-", str(filename or "").strip()).strip("-.")
    return cleaned or "file"


PROJECT_NAMESPACE_MARKER_NAME = ".pdo-namespace.json"


def project_namespace_prefix(organization_id: str, project_public_id: str) -> str:
    """Canonical org-first project prefix: orgs/{org}/projects/{project}/."""
    org = str(organization_id or "").strip()
    project = str(project_public_id or "").strip()
    if not org:
        raise ValueError("organization_id is required for the project namespace")
    if not project:
        raise ValueError("project_public_id is required for the project namespace")
    return f"orgs/{org}/projects/{project}/"


def ensure_project_identity(storage: Any, organization_id: str, organization_public_id: str,
                            project_public_id: str) -> None:
    """Create the stable project descriptor, including for pre-existing projects."""
    root = project_namespace_prefix(organization_id, project_public_id)
    key = storage.build_key(root, "project.json")
    content = json.dumps({
        "schema_version": 1, "organization_public_id": organization_public_id,
        "project_public_id": project_public_id,
    }, sort_keys=True, separators=(",", ":")).encode("utf-8")
    present = storage.read_object(key)
    if present is None:
        legacy = storage.read_object(storage.build_key(root, ".pdo", "project.json"))
        if legacy is not None and legacy != content:
            raise ObjectStorageConfigError("Cloud project identity could not be verified")
        storage.put_object_if_absent(key, content)
        present = storage.read_object(key)
    if present != content:
        raise ObjectStorageConfigError("Cloud project identity could not be verified")


def object_storage_for_request(request: Any) -> "R2ObjectStorage":
    from app.context import runtime_context

    storage = getattr(request.app.state, "object_storage", None)
    if storage is None:
        storage = getattr(runtime_context, "object_storage", None)
    if storage is not None:
        return storage
    return create_object_storage(runtime_context.config or {})


def provision_project_namespace(
    organization_id: str,
    project_public_id: str,
    *,
    storage: Any | None = None,
    require: bool = True,
) -> list[str]:
    """Materialize the cloud project's R2 namespace with marker objects.

    Object stores have no folders. The project directory is the org-first
    logical prefix plus a real marker object:

        orgs/{organization_id}/.pdo-namespace.json
        orgs/{organization_id}/projects/{project_public_id}/.pdo-namespace.json

    Product call sites pass ``require=True``: project creation without a
    namespace is not success. Re-writes are idempotent; every key must stay
    under the organization root.
    """
    from datetime import datetime, timezone

    if storage is None:
        if require:
            raise ObjectStorageConfigError(
                "object storage is not configured; cannot provision the project "
                f"namespace (organization_id={organization_id!r}, "
                f"project_public_id={project_public_id!r})"
            )
        return []

    org = str(organization_id or "").strip()
    project = str(project_public_id or "").strip()
    if not org:
        raise ValueError("organization_id is required for the project namespace")
    if not project:
        raise ValueError("project_public_id is required for the project namespace")

    org_prefix = storage.build_key("orgs", org) + "/"
    keys = [
        storage.build_key("orgs", org, PROJECT_NAMESPACE_MARKER_NAME),
        storage.build_key("orgs", org, "projects", project, PROJECT_NAMESPACE_MARKER_NAME),
    ]
    for key in keys:
        if not str(key).startswith(org_prefix):
            raise ObjectStorageConfigError(
                f"project namespace key {key!r} escapes organization root {org_prefix!r}"
            )

    provisioned_at = datetime.now(timezone.utc).isoformat()
    for key in keys:
        if storage.read_object(key) is not None:
            continue
        scope = "organization" if key == keys[0] else "project"
        payload = json.dumps(
            {
                "kind": "pdo.namespace",
                "scope": scope,
                "organization_id": org,
                "project_public_id": project,
                "provisioned_at": provisioned_at,
            },
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        storage.put_object_bytes(key, payload, "application/json")
    return keys


def _storage_section(config: dict[str, Any]) -> dict[str, Any]:
    return config.get("object_storage", {}) if isinstance(config, dict) else {}


def _r2_section(config: dict[str, Any]) -> dict[str, Any]:
    return config.get("r2", {}) if isinstance(config, dict) else {}


def create_object_storage(config: dict[str, Any]) -> "R2ObjectStorage":
    storage_cfg = _storage_section(config)
    mode = str(
        storage_cfg.get("mode") or os.environ.get("PDO_OBJECT_STORAGE_MODE", "")
    ).strip().lower()
    if mode == "r2":
        return R2ObjectStorage.from_config(config)
    if mode == "file":
        raise ObjectStorageConfigError(
            "local file object storage is disabled; set object_storage.mode=r2 "
            "and provide SOPS-backed R2 configuration"
        )
    if not mode:
        raise ObjectStorageConfigError(
            "object_storage.mode=r2 is required; local file object storage is disabled"
        )
    raise ObjectStorageConfigError(f"Unsupported object_storage.mode={mode!r}")


class R2ObjectStorage:
    mode = "r2"

    def __init__(
        self,
        *,
        bucket: str,
        account_id: str,
        access_key_id: str,
        secret_access_key: str,
        session_token: str | None = None,
        key_prefix: str | None = None,
        endpoint_url: str | None = None,
        client: Any | None = None,
    ) -> None:
        self.bucket = bucket
        self.account_id = account_id
        self.key_prefix = _safe_prefix("pdo" if key_prefix is None and not session_token else key_prefix)
        self.endpoint_url = endpoint_url or f"https://{account_id}.r2.cloudflarestorage.com"
        self._access_key_id = access_key_id
        self._secret_access_key = secret_access_key
        self._session_token = session_token
        if session_token:
            if not re.fullmatch(r"[a-f0-9]{32}", account_id) or self.endpoint_url != (
                f"https://{account_id}.r2.cloudflarestorage.com"
            ):
                raise ObjectStorageConfigError("Temporary R2 credentials require the issuing account's HTTPS endpoint")
            if "\\" in self.key_prefix or any(part in {"", ".", ".."} for part in self.key_prefix.split("/")):
                raise ObjectStorageConfigError("Temporary R2 credentials require an explicit object prefix")
        self._client = client

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> "R2ObjectStorage":
        storage_cfg = _storage_section(config)
        r2_cfg = _r2_section(config)
        bucket = str(
            r2_cfg.get("bucket")
            or os.environ.get("PDO_R2_BUCKET", "")
            or os.environ.get("R2_BUCKET", "")
            or os.environ.get("R2_BUCKET_DEV", "")
            or os.environ.get("R2_BUCKET_PROD", "")
            or os.environ.get("STORAGE_BUCKET", "")
        ).strip()
        endpoint_url = str(
            r2_cfg.get("endpoint_url")
            or os.environ.get("PDO_R2_ENDPOINT_URL", "")
            or os.environ.get("R2_ENDPOINT_URL", "")
            or os.environ.get("STORAGE_ENDPOINT_URL", "")
        ).strip()
        account_id = str(
            r2_cfg.get("account_id")
            or os.environ.get("PDO_R2_ACCOUNT_ID", "")
            or os.environ.get("CLOUDFLARE_ACCOUNT_ID", "")
        ).strip()
        access_key_id = str(
            r2_cfg.get("access_key_id")
            or os.environ.get("PDO_R2_ACCESS_KEY_ID", "")
            or os.environ.get("R2_ACCESS_KEY_ID", "")
            or os.environ.get("STORAGE_ACCESS_KEY", "")
        ).strip()
        secret_access_key = str(
            r2_cfg.get("secret_access_key")
            or os.environ.get("PDO_R2_SECRET_ACCESS_KEY", "")
            or os.environ.get("R2_SECRET_ACCESS_KEY", "")
            or os.environ.get("STORAGE_SECRET_KEY", "")
        ).strip()
        missing = [
            name
            for name, value in {
                "PDO_R2_BUCKET": bucket,
                "PDO_R2_ENDPOINT_URL or PDO_R2_ACCOUNT_ID": endpoint_url or account_id,
                "PDO_R2_ACCESS_KEY_ID": access_key_id,
                "PDO_R2_SECRET_ACCESS_KEY": secret_access_key,
            }.items()
            if not value
        ]
        if missing:
            raise ObjectStorageConfigError(
                "object_storage.mode=r2 requires " + ", ".join(missing)
            )
        session_token = r2_cfg.get("session_token") or os.environ.get("PDO_R2_SESSION_TOKEN")
        key_prefix = storage_cfg.get("key_prefix")
        if os.environ.get("FLY_APP_NAME") == PRODUCTION_FLY_APP and (
            not session_token or bucket != PRODUCTION_R2_BUCKET or key_prefix != PRODUCTION_R2_PREFIX
        ):
            raise ObjectStorageConfigError("Production Files requires its scoped temporary R2 grant and object prefix")
        return cls(
            bucket=bucket,
            account_id=account_id,
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
            session_token=session_token,
            key_prefix=str(key_prefix) if key_prefix else None,
            endpoint_url=endpoint_url or None,
        )

    def _client_or_create(self):
        if self._client is None:
            import boto3
            from botocore.client import Config as BotoConfig

            self._client = boto3.client(
                service_name="s3",
                endpoint_url=self.endpoint_url,
                aws_access_key_id=self._access_key_id,
                aws_secret_access_key=self._secret_access_key,
                aws_session_token=self._session_token,
                region_name="auto",
                config=BotoConfig(
                    signature_version="s3v4",
                    s3={"addressing_style": "path"},
                    # R2's full-object checksum differs from the SDK's optional CRC32 trailer.
                    request_checksum_calculation="when_required" if self._session_token else None,
                ),
            )
        return self._client

    def build_key(self, *parts: str) -> str:
        cleaned = [str(part or "").strip().strip("/") for part in parts]
        pieces = [part for part in (self.key_prefix, *cleaned) if part]
        return "/".join(pieces)

    def _key(self, namespace: str, filename: str) -> str:
        return self.build_key(namespace, filename)

    def _scoped_key(self, key: str) -> str:
        if self._session_token and (
            not key.startswith(self.key_prefix + "/")
            or any(part in {"", ".", ".."} for part in key.split("/"))
            or "\\" in key
        ):
            raise ObjectStorageConfigError("Object key is outside the configured R2 credential prefix")
        return key

    def upload_target(self, object_key: str, content_type: str) -> UploadTarget:
        url = self._client_or_create().generate_presigned_url(
            "put_object",
            Params={
                "Bucket": self.bucket,
                "Key": self._scoped_key(object_key),
                "ContentType": content_type,
            },
            ExpiresIn=PRESIGN_EXPIRES_SECONDS,
        )
        return UploadTarget(
            url=url,
            method="PUT",
            headers={"Content-Type": content_type},
            kind="presigned",
        )

    def put_upload(self, filename: str, content: bytes, content_type: str | None = None) -> StoredObject:
        key = self._key("uploads", filename)
        ct = content_type or _content_type(filename)
        self._client_or_create().put_object(
            Bucket=self.bucket,
            Key=self._scoped_key(key),
            Body=content,
            ContentType=ct,
        )
        return StoredObject(filename=filename, key=key, url=f"/uploads/{filename}", content_type=ct)

    def copy_upload(self, src: Path, filename: str) -> StoredObject:
        return self.put_upload(filename, src.read_bytes(), _content_type(filename))

    def get_upload(self, filename: str) -> LoadedObject | None:
        key = self._key("uploads", filename)
        try:
            response = self._client_or_create().get_object(Bucket=self.bucket, Key=self._scoped_key(key))
        except Exception as exc:
            response = getattr(exc, "response", {})
            error = response.get("Error", {}) if isinstance(response, dict) else {}
            code = str(error.get("Code", ""))
            if exc.__class__.__name__ == "NoSuchKey" or code in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise
        body = response["Body"].read()
        return LoadedObject(body, response.get("ContentType") or _content_type(filename))

    def read_object(self, object_key: str) -> bytes | None:
        try:
            response = self._client_or_create().get_object(Bucket=self.bucket, Key=self._scoped_key(object_key))
        except Exception as exc:
            response = getattr(exc, "response", {})
            error = response.get("Error", {}) if isinstance(response, dict) else {}
            code = str(error.get("Code", ""))
            if exc.__class__.__name__ == "NoSuchKey" or code in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise
        return response["Body"].read()

    def read_object_bounded(self, object_key: str, max_bytes: int) -> bytes | None:
        """Read an object body while enforcing a hard cap on buffered bytes.

        HEAD/recorded sizes can go stale if the object is replaced between the
        metadata check and the read, so the cap is enforced on the actual
        response stream. Raises OverflowError when the body exceeds max_bytes.
        """
        limit = int(max_bytes)
        if limit < 0:
            raise ValueError("max_bytes must not be negative")
        try:
            response = self._client_or_create().get_object(
                Bucket=self.bucket, Key=self._scoped_key(object_key)
            )
        except Exception as exc:
            response = getattr(exc, "response", {})
            error = response.get("Error", {}) if isinstance(response, dict) else {}
            code = str(error.get("Code", ""))
            if exc.__class__.__name__ == "NoSuchKey" or code in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise
        body = response["Body"]
        declared = response.get("ContentLength")
        if declared is not None and int(declared) > limit:
            close = getattr(body, "close", None)
            if callable(close):
                close()
            raise OverflowError("object body exceeds byte limit")
        chunks: list[bytes] = []
        total = 0
        try:
            while True:
                chunk = body.read(min(64 * 1024, limit - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise OverflowError("object body exceeds byte limit")
                chunks.append(chunk)
        finally:
            close = getattr(body, "close", None)
            if callable(close):
                close()
        return b"".join(chunks)

    def put_object_if_absent(self, object_key: str, content: bytes) -> bool:
        """Conditional JSON create. Callers verify the winner before publishing a reference."""
        from botocore.exceptions import ClientError

        try:
            self._client_or_create().put_object(
                Bucket=self.bucket, Key=self._scoped_key(object_key), Body=content,
                ContentType="application/json", IfNoneMatch="*",
            )
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code")) in {"PreconditionFailed", "412"}:
                return False
            raise
        return True

    def put_object_bytes(
        self,
        object_key: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Put arbitrary tenant-scoped blob. Caller must build key with tenant id."""
        key = str(object_key or "").strip().strip("/")
        if not key:
            raise ValueError("object_key is required")
        self._client_or_create().put_object(
            Bucket=self.bucket,
            Key=self._scoped_key(key),
            Body=content,
            ContentType=content_type,
        )
        return key

    def head_object(self, object_key: str) -> StoredObjectStat | None:
        try:
            response = self._client_or_create().head_object(Bucket=self.bucket, Key=self._scoped_key(object_key))
        except Exception as exc:
            response = getattr(exc, "response", {})
            error = response.get("Error", {}) if isinstance(response, dict) else {}
            code = str(error.get("Code", ""))
            if exc.__class__.__name__ == "NoSuchKey" or code in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise
        return StoredObjectStat(
            byte_size=int(response.get("ContentLength") or 0),
            checksum_sha256=None,
        )

    def delete_upload_url(self, url: str) -> None:
        filename = _filename_from_upload_url(url)
        if not filename:
            return
        self.delete_object(self._key("uploads", filename))

    def delete_object(self, object_key: str) -> None:
        self._client_or_create().delete_object(Bucket=self.bucket, Key=self._scoped_key(object_key))

    def download_url(self, object_key: str, filename: str) -> str:
        disposition = f'attachment; filename="{safe_object_filename(filename)}"'
        return self._client_or_create().generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": self._scoped_key(object_key),
                "ResponseContentDisposition": disposition,
            },
            ExpiresIn=PRESIGN_EXPIRES_SECONDS,
        )

    def persist_export(self, filename: str, content: bytes) -> str | None:
        key = self.build_key("exports", filename)
        return self.put_object_bytes(key, content, content_type="application/zip")

    def resolve_attachment(self, attachment: dict[str, Any]) -> dict[str, Any]:
        out = dict(attachment)
        filename = _filename_from_upload_url(str(out.get("url", "")))
        if filename:
            out["storage_key"] = self._key("uploads", filename)
            out["storage_backend"] = "r2"
        return out


def _filename_from_upload_url(url: str) -> str | None:
    if not url.startswith("/uploads/"):
        return None
    filename = url.split("/")[-1]
    if not filename or "/" in filename or "\\" in filename or filename in {".", ".."}:
        return None
    return filename
