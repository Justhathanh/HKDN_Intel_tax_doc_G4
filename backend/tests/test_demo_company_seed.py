"""Canonical demo tenant data must match Dataset Generator buyer profiles."""
from app.db import SessionLocal
from app.domain_models import TaxEntity
from app.models import Client
from scripts.seed_demo_accounts import COMPANIES, _client


EXPECTED = [
    ("CÔNG TY TNHH KHÁCH HÀNG DOANH NGHIỆP MẪU A", "9911112222",
     "Số 456 Đường Võ Văn Tần, Phường 5, Quận 3, TP. Hồ Chí Minh"),
    ("CÔNG TY CỔ PHẦN ĐỐI TÁC KẾ TOÁN DEMO B", "9922223333",
     "Số 79 Đường Điện Biên Phủ, Quận Bình Thạnh, TP. Hồ Chí Minh"),
    ("DOANH NGHIỆP TƯ NHÂN THỬ NGHIỆM C", "9933334444-002",
     "Số 12 Đường Xa Lộ Hà Nội, TP. Thủ Đức, TP. Hồ Chí Minh"),
]


def test_demo_companies_match_canonical_dataset_buyers():
    assert [(name, tax_id, address) for name, tax_id, address, _ in COMPANIES] == EXPECTED


def test_seed_updates_legacy_client_without_changing_its_identity(api):
    name, tax_id, address, legacy_tax_id = COMPANIES[0]
    with SessionLocal() as db:
        client = Client(name="Legacy sample A", tax_id=legacy_tax_id)
        db.add(client)
        db.flush()
        entity = TaxEntity(client_id=client.id, tax_id=legacy_tax_id,
                           legal_name="Legacy sample A", address="Old address")
        db.add(entity)
        db.commit()
        client_id = client.id
        entity_id = entity.id

    with SessionLocal() as db:
        updated = _client(db, name, tax_id, address, legacy_tax_id)
        db.commit()
        assert updated.id == client_id
        assert updated.name == name and updated.tax_id == tax_id
        entity = db.get(TaxEntity, entity_id)
        assert entity.tax_id == tax_id
        assert entity.legal_name == name and entity.address == address
