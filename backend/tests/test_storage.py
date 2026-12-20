"""Kho bản gốc ghi một lần: nhiều request cùng file chạy đồng thời không được lỗi (sửa lỗi CI PR #10)."""
import hashlib
import threading
from pathlib import Path

import pytest

from app.storage import LocalWriteOnceStore, OriginalExists, StorageIntegrityError

DATA = b"x" * (8 * 1024 * 1024)  # file lớn để việc ghi kéo dài, dễ lộ tranh chấp
DIGEST = hashlib.sha256(DATA).hexdigest()


def test_concurrent_put_never_exposes_partial_file(tmp_path):
    store = LocalWriteOnceStore(str(tmp_path))
    start, errors, seen = threading.Barrier(12), [], []

    def worker():
        start.wait()
        try:
            key = store.put("c1", DIGEST, DATA)
        except OriginalExists as exc:  # Duplicate normal: must read the complete original.
            key = str(exc)
        except Exception as exc:
            errors.append(exc)
            return
        try:
            seen.append(hashlib.sha256(store.get(key)).hexdigest())
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and seen == [DIGEST] * 12
    assert [p.name for p in (tmp_path / "c1").iterdir()] == [DIGEST]  # không sót file tạm


def test_put_is_still_write_once(tmp_path):
    store = LocalWriteOnceStore(str(tmp_path))
    store.put("c1", DIGEST, DATA)
    try:
        store.put("c1", DIGEST, b"khac")
        raise AssertionError("phải báo OriginalExists")
    except Exception as exc:
        assert type(exc).__name__ == "OriginalExists"
    assert store.get(f"c1/{DIGEST}") == DATA


def test_first_write_is_independent_of_non_strict_resolve(tmp_path, monkeypatch):
    store = LocalWriteOnceStore(str(tmp_path))
    target = tmp_path / "c1" / DIGEST
    original_resolve = Path.resolve

    def inconsistent_resolve(path, *args, **kwargs):
        if path == target and not path.exists():
            # Model a transient non-strict path resolution mismatch during mkdir.
            return tmp_path / "transient" / DIGEST
        return original_resolve(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "resolve", inconsistent_resolve)
        assert store.put("c1", DIGEST, DATA) == f"c1/{DIGEST}"
    assert store.get(f"c1/{DIGEST}") == DATA


@pytest.mark.parametrize("component", ["tenant", "original"])
def test_local_storage_rejects_symlink_components(tmp_path, component):
    root = tmp_path / "originals"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    external_file = outside / DIGEST
    external_file.write_bytes(b"external")
    tenant = root / "c1"
    try:
        if component == "tenant":
            tenant.symlink_to(outside, target_is_directory=True)
        else:
            tenant.mkdir()
            (tenant / DIGEST).symlink_to(external_file)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation unavailable on this platform/account")
    store = LocalWriteOnceStore(str(root))
    with pytest.raises(StorageIntegrityError, match="invalid_original_reference"):
        store.get(f"c1/{DIGEST}")
    with pytest.raises(StorageIntegrityError, match="invalid_original_reference"):
        store.put("c1", DIGEST, DATA)
    assert external_file.read_bytes() == b"external"


def test_local_storage_rejects_wrong_path_types(tmp_path):
    store = LocalWriteOnceStore(str(tmp_path))
    tenant = tmp_path / "c1"
    tenant.write_bytes(b"not a directory")
    with pytest.raises(StorageIntegrityError, match="invalid_original_reference"):
        store.put("c1", DIGEST, DATA)
    tenant.unlink()
    tenant.mkdir()
    (tenant / DIGEST).mkdir()
    with pytest.raises(StorageIntegrityError, match="invalid_original_reference"):
        store.get(f"c1/{DIGEST}")


def test_local_storage_rejects_windows_reparse_directory(tmp_path, monkeypatch):
    import stat
    from types import SimpleNamespace

    store = LocalWriteOnceStore(str(tmp_path))
    tenant = tmp_path / "c1"
    tenant.mkdir()
    original_lstat = Path.lstat

    def reparse_lstat(path, *args, **kwargs):
        if path == tenant:
            return SimpleNamespace(st_mode=stat.S_IFDIR,
                                   st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return original_lstat(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", reparse_lstat)
        with pytest.raises(StorageIntegrityError, match="invalid_original_reference"):
            store.put("c1", DIGEST, DATA)
