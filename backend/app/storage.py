"""Kho ban goc ghi mot lan (ING 04). Sprint 1 thay bang MinIO object lock."""
import os
import hashlib
import tempfile
import stat
from pathlib import Path


class OriginalExists(Exception):
    pass


class LocalWriteOnceStore:
    def __init__(self, root: str | None = None):
        self.root = Path(root or os.getenv("ORIGINALS_DIR", "./originals"))

    def put(self, client_id: str, sha256: str, data: bytes) -> str:
        key = _key(client_id, sha256)
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        # Recheck after mkdir, including a directory another writer just created.
        path = self._path(key)
        if path.exists():
            raise OriginalExists(key)
        if hashlib.sha256(data).hexdigest() != sha256:
            raise StorageIntegrityError("original_tampered")
        # Ghi ra file tam truoc roi moi gan ten chinh thuc bang os.link: link la thao tac nguyen tu va
        # bao loi neu ten da ton tai, nen khong ai doc thay file dang ghi do, va van khong ghi de duoc.
        # (Truoc day mo truc tiep bang "xb": request khac thay file da ton tai nhung moi ghi mot phan,
        # so ma bam khong khop va tra loi 500 -> CI chap chon o test_concurrent_uploads.)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.link(tmp, path)
        except FileExistsError as exc:
            raise OriginalExists(key) from exc
        finally:
            os.unlink(tmp)
        return key

    def _path(self, key):
        try:
            client_id, digest = key.split("/")
            if _key(client_id, digest) != key:
                raise ValueError()
        except (ValueError, StorageIntegrityError):
            raise StorageIntegrityError("invalid_original_reference") from None
        # Do not compare two non-strict resolve() calls on a path another
        # writer may be creating. On Windows they can observe different
        # filesystem states and reject a valid tenant/hash reference.
        tenant = self.root / client_id
        path = tenant / digest
        for entry, expected_type in ((tenant, stat.S_ISDIR), (path, stat.S_ISREG)):
            try:
                info = entry.lstat()
            except FileNotFoundError:
                # A missing tenant or original is valid before the first write.
                break
            # Reject symlinks, Windows junctions/reparse points, and special
            # files without following them. The configured root is trusted.
            if (not expected_type(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                raise StorageIntegrityError("invalid_original_reference")
        return path

    def matches(self, key, client_id, digest):
        try:
            return key == _key(client_id, digest)
        except StorageIntegrityError:
            return False

    def get(self, key: str) -> bytes:
        with self._path(key).open("rb") as handle:
            data = handle.read(20 * 1024 * 1024 + 1)
        if len(data) > 20 * 1024 * 1024:
            raise StorageIntegrityError("original_tampered")
        return data


class StorageIntegrityError(Exception):
    pass


def _key(client_id, sha256):
    import re
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", client_id) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise StorageIntegrityError("invalid_original_reference")
    return f"{client_id}/{sha256}"


class S3WriteOnceStore:
    """Opt-in version-pinned storage. Bucket must have default COMPLIANCE retention.
    Existing local originals stay readable via local store until migrated separately.
    """
    def __init__(self, bucket, client=None, local=None):
        if not bucket:
            raise ValueError("ORIGINALS_S3_BUCKET is required")
        if client is None:
            import boto3
            client = boto3.client("s3", endpoint_url=os.getenv("ORIGINALS_S3_ENDPOINT") or None)
        self.client, self.bucket = client, bucket
        self.local = local or LocalWriteOnceStore()

    @staticmethod
    def _ref(key, version):
        from urllib.parse import quote
        if not version or version == "null":
            raise StorageIntegrityError("missing_object_version")
        ref = f"s3:{key}#{quote(version, safe='')}"
        if len(ref) > 512:
            raise StorageIntegrityError("object_reference_too_long")
        return ref

    @staticmethod
    def _parse(ref):
        from urllib.parse import unquote
        try:
            key, version = ref.removeprefix("s3:").split("#", 1)
            tenant, digest = key.split("/")
            if not version or _key(tenant, digest) != key:
                raise ValueError()
            return key, unquote(version)
        except (ValueError, StorageIntegrityError):
            raise StorageIntegrityError("invalid_original_reference") from None

    def matches(self, ref, client_id, digest):
        if not ref.startswith("s3:"):
            return self.local.matches(ref, client_id, digest)
        try:
            key, _ = self._parse(ref)
            return key == _key(client_id, digest)
        except StorageIntegrityError:
            return False

    def _check_lock(self):
        cfg = self.client.get_object_lock_configuration(Bucket=self.bucket)["ObjectLockConfiguration"]
        default = cfg.get("Rule", {}).get("DefaultRetention", {})
        if cfg.get("ObjectLockEnabled") != "Enabled" or default.get("Mode") != "COMPLIANCE" or not (
                default.get("Days", 0) > 0 or default.get("Years", 0) > 0):
            raise StorageIntegrityError("object_lock_required")

    def _check_version_lock(self, key, version):
        from datetime import datetime, timezone
        retention = self.client.get_object_retention(Bucket=self.bucket, Key=key, VersionId=version)["Retention"]
        if retention.get("Mode") != "COMPLIANCE" or retention.get("RetainUntilDate", datetime.min.replace(
                tzinfo=timezone.utc)) <= datetime.now(timezone.utc):
            raise StorageIntegrityError("object_lock_required")

    def put(self, client_id, sha256, data):
        from botocore.exceptions import ClientError
        import base64
        import hashlib
        key = _key(client_id, sha256)
        if hashlib.sha256(data).hexdigest() != sha256:
            raise StorageIntegrityError("original_tampered")
        self._check_lock()
        try:
            result = self.client.put_object(Bucket=self.bucket, Key=key, Body=data,
                                            IfNoneMatch="*", ChecksumSHA256=base64.b64encode(
                                                bytes.fromhex(sha256)).decode())
        except ClientError as exc:
            if exc.response["Error"]["Code"] not in ("PreconditionFailed", "412"):
                raise
            version = self.client.head_object(Bucket=self.bucket, Key=key).get("VersionId")
            ref = self._ref(key, version)
            self._check_version_lock(key, version)
            raise OriginalExists(ref) from None
        version = result.get("VersionId")
        ref = self._ref(key, version)
        self._check_version_lock(key, version)
        return ref

    def get(self, ref):
        from botocore.exceptions import ClientError
        if not ref.startswith("s3:"):
            return self.local.get(ref)
        key, version = self._parse(ref)
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key, VersionId=version)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("NoSuchKey", "NoSuchVersion", "404"):
                raise FileNotFoundError() from None
            raise
        body = response["Body"]
        try:
            # At most 20 MiB plus one byte; never serve arbitrarily large tampered objects.
            data = body.read(20 * 1024 * 1024 + 1)
            if len(data) > 20 * 1024 * 1024 or response.get("VersionId") != version:
                raise StorageIntegrityError("original_tampered")
            return data
        finally:
            body.close()


def create_store():
    backend = os.getenv("ORIGINALS_BACKEND", "local")
    if backend == "s3":
        return S3WriteOnceStore(os.getenv("ORIGINALS_S3_BUCKET"))
    if backend != "local":
        raise ValueError("Invalid ORIGINALS_BACKEND")
    return LocalWriteOnceStore()
