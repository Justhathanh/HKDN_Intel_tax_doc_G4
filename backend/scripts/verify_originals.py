"""Read-only operator command: python -m scripts.verify_originals.
Run with authorized DB/storage credentials. Exit 1 if any integrity fails.
"""
import argparse
import json

from sqlalchemy import select

from app import audit, integrity
from app.db import SessionLocal
from app.models import Document
from app.storage import create_store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client-id", help="Optional client UUID; default checks all clients")
    args = parser.parse_args()
    store = create_store()
    cid = audit.correlation()
    count = failed = 0
    last = ""
    while True:
        with SessionLocal() as db:
            stmt = select(Document).where(Document.id > last).order_by(Document.id).limit(100)
            if args.client_id:
                stmt = stmt.where(Document.client_id == args.client_id)
            docs = db.scalars(stmt).all()
            if not docs:
                break
            for doc in docs:
                count += 1
                try:
                    integrity.verified_read(store, doc)
                except integrity.IntegrityFailure as exc:
                    failed += 1
                    integrity.record_failure(db, doc, "service:integrity-check", cid, exc.code)
                else:
                    audit.record(db, client_id=doc.client_id, actor="service:integrity-check",
                                 action="integrity_verified", entity_type="document",
                                 entity_id=doc.id, cid=cid)
            last = docs[-1].id
            db.commit()
    print(json.dumps({"correlation_id": cid, "checked": count, "failed": failed}))
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
