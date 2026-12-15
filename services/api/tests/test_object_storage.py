import io
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.object_storage import (  # noqa: E402
    ObjectStorageConfigError,
    R2ObjectStorage,
    create_object_storage,
)
from app.config import _apply_env_overrides  # noqa: E402


R2_ENV_VARS = [
    "PDO_R2_BUCKET",
    "PDO_R2_ENDPOINT_URL",
    "PDO_R2_ACCOUNT_ID",
    "PDO_R2_ACCESS_KEY_ID",
    "PDO_R2_SECRET_ACCESS_KEY",
    "PDO_R2_SESSION_TOKEN",
    "FLY_APP_NAME",
    "R2_BUCKET",
    "R2_BUCKET_DEV",
    "R2_BUCKET_PROD",
    "R2_ENDPOINT_URL",
    "R2_ACCESS_KEY_ID",
    "R2_SECRET_ACCESS_KEY",
    "STORAGE_BUCKET",
    "STORAGE_ENDPOINT_URL",
    "STORAGE_ACCESS_KEY",
    "STORAGE_SECRET_KEY",
    "CLOUDFLARE_ACCOUNT_ID",
]


class StorageError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class RecordingS3Client:
    def __init__(self) -> None:
        self.puts = []
        self.deletes = []
        self.get_content = b"uploaded-bytes"
        self.get_content_type = "image/png"
        self.get_error: Exception | None = None

    def put_object(self, **kwargs):
        self.puts.append(kwargs)
        return {}

    def get_object(self, **kwargs):
        if self.get_error:
            raise self.get_error
        return {
            "Body": io.BytesIO(self.get_content),
            "ContentType": self.get_content_type,
        }

    def delete_object(self, **kwargs):
        self.deletes.append(kwargs)
        return {}


class R2ObjectStorageTests(unittest.TestCase):
    def setUp(self):
        self._saved = {name: os.environ.get(name) for name in R2_ENV_VARS}
        for name in R2_ENV_VARS:
            os.environ.pop(name, None)

    def tearDown(self):
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value

    def test_r2_mode_requires_complete_config(self):
        with self.assertRaises(ObjectStorageConfigError):
            create_object_storage({"object_storage": {"mode": "r2"}})

    def test_missing_or_file_mode_is_rejected(self):
        with self.assertRaises(ObjectStorageConfigError):
            create_object_storage({})
        with self.assertRaises(ObjectStorageConfigError):
            create_object_storage({"object_storage": {"mode": "file"}})

    def test_r2_config_accepts_repo_standard_env_fallbacks(self):
        os.environ["R2_BUCKET_DEV"] = "pdo-dev-bucket"
        os.environ["R2_ENDPOINT_URL"] = "https://example.r2.cloudflarestorage.com"
        os.environ["R2_ACCESS_KEY_ID"] = "access-key"
        os.environ["R2_SECRET_ACCESS_KEY"] = "secret-key"

        storage = create_object_storage(
            {
                "object_storage": {
                    "mode": "r2",
                    "key_prefix": "custom-prefix",
                }
            }
        )

        self.assertIsInstance(storage, R2ObjectStorage)
        self.assertEqual(storage.bucket, "pdo-dev-bucket")
        self.assertEqual(storage.endpoint_url, "https://example.r2.cloudflarestorage.com")
        self.assertEqual(storage.key_prefix, "custom-prefix")

    def test_r2_upload_export_load_delete_and_resolve(self):
        client = RecordingS3Client()
        storage = R2ObjectStorage(
            bucket="pdo-dev-bucket",
            account_id="account-id",
            access_key_id="access-key",
            secret_access_key="secret-key",
            key_prefix="pdo-test",
            client=client,
        )

        stored = storage.put_upload("sample.png", b"abc", "image/png")
        export_key = storage.persist_export("archive.zip", b"zip")
        loaded = storage.get_upload("sample.png")
        resolved = storage.resolve_attachment({"name": "sample", "url": stored.url})
        storage.delete_upload_url(stored.url)

        self.assertEqual(stored.url, "/uploads/sample.png")
        self.assertEqual(stored.key, "pdo-test/uploads/sample.png")
        self.assertEqual(export_key, "pdo-test/exports/archive.zip")
        self.assertEqual(loaded.content, b"uploaded-bytes")
        self.assertEqual(loaded.content_type, "image/png")
        self.assertEqual(client.puts[0]["Key"], "pdo-test/uploads/sample.png")
        self.assertEqual(client.puts[0]["ContentType"], "image/png")
        self.assertEqual(client.puts[1]["Key"], "pdo-test/exports/archive.zip")
        self.assertEqual(client.puts[1]["ContentType"], "application/zip")
        self.assertEqual(client.deletes[0]["Key"], "pdo-test/uploads/sample.png")
        self.assertEqual(resolved["storage_key"], "pdo-test/uploads/sample.png")
        self.assertEqual(resolved["storage_backend"], "r2")
        self.assertNotIn("file_path", resolved)

    def test_production_upload_and_download_use_the_session_token_in_the_signature(self):
        account = "a" * 32
        token = "synthetic/session+token="
        env = {
            "FLY_APP_NAME": "pdo-leg10bench-api",
            "PDO_OBJECT_STORAGE_MODE": "r2", "PDO_OBJECT_STORAGE_KEY_PREFIX": "pdo/prod",
            "PDO_R2_ACCOUNT_ID": account, "PDO_R2_BUCKET": "kai-chattr-prod",
            "PDO_R2_ACCESS_KEY_ID": "test-access", "PDO_R2_SECRET_ACCESS_KEY": "test-secret",
            "PDO_R2_SESSION_TOKEN": token,
        }
        with patch.dict(os.environ, env, clear=True):
            config = {}
            _apply_env_overrides(config)
            self.assertEqual(config["r2"]["session_token"], token)
            storage = create_object_storage(config)
            key = storage.build_key("files", "example.txt")
            upload = storage.upload_target(key, "text/plain")
            self.assertEqual((upload.method, upload.headers), ("PUT", {"Content-Type": "text/plain"}))
            for url in (upload.url, storage.download_url(key, "example.txt")):
                parsed = urlsplit(url)
                self.assertEqual(parsed.scheme, "https")
                self.assertEqual(parsed.netloc, account + ".r2.cloudflarestorage.com")
                self.assertEqual(parsed.path, "/kai-chattr-prod/pdo/prod/files/example.txt")
                self.assertEqual(parse_qs(parsed.query)["X-Amz-Security-Token"], [token])
            for bucket, prefix, session in [
                ("other", "pdo/prod", token), ("kai-chattr-prod", "pdo", token),
                ("kai-chattr-prod", "pdo/prod", ""),
            ]:
                with self.subTest(bucket=bucket, prefix=prefix, temporary=bool(session)):
                    with patch.dict(os.environ, {"PDO_R2_SESSION_TOKEN": session}):
                        bad = {"r2": {**config["r2"], "bucket": bucket, "session_token": session},
                               "object_storage": {"mode": "r2", "key_prefix": prefix}}
                        with self.assertRaises(ObjectStorageConfigError):
                            create_object_storage(bad)

    def test_key_only_client_presigns_with_its_existing_custom_endpoint(self):
        storage = R2ObjectStorage(bucket="custom", account_id="", endpoint_url="https://s3.example.test",
                                  access_key_id="access", secret_access_key="secret")
        parsed = urlsplit(storage.download_url(storage.build_key("file"), "file"))
        self.assertEqual((parsed.netloc, parsed.path), ("s3.example.test", "/custom/pdo/file"))
        self.assertNotIn("X-Amz-Security-Token", parse_qs(parsed.query))

    def test_scoped_server_write_sends_ordinary_bytes_with_the_session_header(self):
        storage = R2ObjectStorage(bucket="kai-chattr-prod", account_id="a" * 32, access_key_id="test",
                                  secret_access_key="test", session_token="synthetic", key_prefix="pdo/prod")

        class CheckedRequest(Exception):
            pass

        def inspect_request(request, **kwargs):
            self.assertEqual(request.headers["X-Amz-Security-Token"], b"synthetic")
            self.assertNotIn("x-amz-trailer", request.headers)
            self.assertNotIn("Transfer-Encoding", request.headers)
            self.assertEqual(request.body.read(), b"payload")
            raise CheckedRequest

        storage._client_or_create().meta.events.register_first("before-send.s3.PutObject", inspect_request)
        with self.assertRaises(CheckedRequest):
            storage.put_object_bytes("pdo/prod/object", b"payload")

    def test_temporary_credentials_reject_foreign_endpoints_and_keys_before_io(self):
        account = "a" * 32
        client = Mock()
        params = dict(bucket="kai-chattr-prod", account_id=account, access_key_id="access",
                      secret_access_key="secret", session_token="session", key_prefix="pdo/prod", client=client)
        for endpoint in [f"http://{account}.r2.cloudflarestorage.com",
                         "https://" + "b" * 32 + ".r2.cloudflarestorage.com", "https://other.invalid"]:
            with self.assertRaises(ObjectStorageConfigError):
                R2ObjectStorage(**params, endpoint_url=endpoint)
        for prefix in [None, "", "..", "pdo/../backup", "pdo\\prod"]:
            with self.assertRaises(ObjectStorageConfigError):
                R2ObjectStorage(**{**params, "key_prefix": prefix})
        storage = R2ObjectStorage(**params)
        for key in ["pdo/prod", "pdo/production/file", "pdo/prod/../backup", "pdo/prod/./a",
                    "pdo/prod//a", "pdo/prod/..\\backup"]:
            for operation in [storage.head_object, storage.delete_object, storage.read_object,
                              lambda k: storage.upload_target(k, "text/plain"),
                              lambda k: storage.download_url(k, "file"), lambda k: storage.put_object_bytes(k, b"x")]:
                with self.subTest(key=key, operation=operation.__name__), self.assertRaises(ObjectStorageConfigError):
                    operation(key)
        self.assertEqual(client.mock_calls, [])

    def test_r2_get_upload_only_swallows_missing_object_errors(self):
        client = RecordingS3Client()
        storage = R2ObjectStorage(
            bucket="pdo-dev-bucket",
            account_id="account-id",
            access_key_id="access-key",
            secret_access_key="secret-key",
            client=client,
        )

        client.get_error = StorageError("NoSuchKey")
        self.assertIsNone(storage.get_upload("missing.png"))

        client.get_error = StorageError("AccessDenied")
        with self.assertRaises(StorageError):
            storage.get_upload("private.png")

    def test_put_object_bytes_and_read_object_round_trip(self):
        client = RecordingS3Client()
        client.get_content = b"sqlite-bytes"
        storage = R2ObjectStorage(
            bucket="pdo-dev-bucket",
            account_id="account-id",
            access_key_id="access-key",
            secret_access_key="secret-key",
            key_prefix="pdo",
            client=client,
        )
        key = storage.build_key("ws-1", "agents", "kathleen", "memory.db")
        self.assertEqual(key, "pdo/ws-1/agents/kathleen/memory.db")
        returned = storage.put_object_bytes(key, b"sqlite-bytes", content_type="application/x-sqlite3")
        self.assertEqual(returned, key)
        self.assertEqual(client.puts[0]["Key"], key)
        self.assertEqual(client.puts[0]["ContentType"], "application/x-sqlite3")
        body = storage.read_object(key)
        self.assertEqual(body, b"sqlite-bytes")


if __name__ == "__main__":
    unittest.main()
