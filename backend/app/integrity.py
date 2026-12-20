"""Shared original verification for download, explicit verification and worker."""
import hashlib
import hmac

from botocore.exceptions import BotoCoreError, ClientError

from . import audit
from .storage import StorageIntegrityError


class IntegrityFailure(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def verified_read(store, document, extra_hash=None):
    # The tenant/hash in the reference must match authoritative DB data.
    if not store.matches(document.storage_key, document.client_id, document.sha256):
        raise IntegrityFailure("original_tampered")
    try:
        data = store.get(document.storage_key)
    except FileNotFoundError:
        raise IntegrityFailure("original_missing") from None
    except StorageIntegrityError:
        raise IntegrityFailure("original_tampered") from None
    except (OSError, BotoCoreError, ClientError):
        raise IntegrityFailure("original_storage_unavailable") from None
    digest = hashlib.sha256(data).hexdigest()
    if not hmac.compare_digest(digest, document.sha256) or (
            extra_hash is not None and not hmac.compare_digest(digest, extra_hash)):
        raise IntegrityFailure("original_tampered")
    return data


def record_failure(db, document, actor, cid, code, **metadata):
    audit.record(db, client_id=document.client_id, actor=actor, cid=cid,
                 action="integrity_failure", entity_type="document", entity_id=document.id,
                 outcome="failure", error_code=code, **metadata)
