"""Test ST09 - OCR Preprocessing (G4T-63)."""
import hashlib
import io
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFilter

from app.jobs import JobError
from app.ocr_preprocessing import (
    MAX_IMAGE_DIMENSION,
    preprocess_image_bytes,
)


def _make_invoice_like_image(blur: bool = False, width: int = 1200, height: int = 1600) -> bytes:
    img = Image.new("RGB", (width, height), color="white")
    draw = ImageDraw.Draw(img)
    for y in range(100, height - 100, 60):
        draw.rectangle([100, y, width - 100, y + 20], fill="black")
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(radius=6))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_preprocess_valid_image_preserves_original_bytes(tmp_path: Path):
    raw_bytes = _make_invoice_like_image(blur=False)
    orig_sha = hashlib.sha256(raw_bytes).hexdigest()

    res = preprocess_image_bytes(raw_bytes, document_id="doc-valid-01", work_dir=tmp_path)

    # File gốc không bị thay đổi
    assert hashlib.sha256(raw_bytes).hexdigest() == orig_sha
    # Working copy được tạo ra độc lập
    working_file = Path(res.working_copy_path)
    assert working_file.exists()
    assert res.working_sha256 != orig_sha
    assert res.is_blurry is False
    assert "low_image_quality_blur" not in res.warnings


def test_preprocess_blurry_image_emits_warning(tmp_path: Path):
    blur_bytes = _make_invoice_like_image(blur=True)

    res = preprocess_image_bytes(blur_bytes, document_id="doc-blur-01", work_dir=tmp_path)

    assert res.is_blurry is True
    assert "low_image_quality_blur" in res.warnings
    assert Path(res.working_copy_path).exists()


def test_preprocess_low_resolution_upscales_working_copy(tmp_path: Path):
    small_bytes = _make_invoice_like_image(blur=False, width=400, height=500)

    res = preprocess_image_bytes(small_bytes, document_id="doc-small-01", work_dir=tmp_path)

    assert res.resized is True
    assert res.processed_width == 1900
    assert "low_resolution_upscaled" in res.warnings


def test_preprocess_corrupted_and_oversized_raise_clear_errors(tmp_path: Path):
    with pytest.raises(JobError) as exc_empty:
        preprocess_image_bytes(b"", document_id="doc-empty", work_dir=tmp_path)
    assert exc_empty.value.code == "corrupted_image"

    with pytest.raises(JobError) as exc_fake:
        preprocess_image_bytes(b"not-a-real-image-file", document_id="doc-fake", work_dir=tmp_path)
    assert exc_fake.value.code == "corrupted_image"

    huge_img = Image.new("L", (MAX_IMAGE_DIMENSION + 100, 100), color=255)
    buf = io.BytesIO()
    huge_img.save(buf, format="PNG")
    with pytest.raises(JobError) as exc_huge:
        preprocess_image_bytes(buf.getvalue(), document_id="doc-huge", work_dir=tmp_path)
    assert exc_huge.value.code == "image_too_large"


def test_preprocess_against_synthetic_dataset_samples(tmp_path: Path):
    """Chạy kiểm chứng thực tế trên ảnh nét & ảnh _blur.jpg từ bộ dataset sẵn nếu có trên máy."""
    # Dataset là repo riêng, không phải dependency bắt buộc của backend. Tìm từ env,
    # thư mục repo hiện tại và các thư mục cha; chạy trong Docker không có dataset thì skip.
    import os

    candidates = []
    configured_root = os.getenv("THTAX_DATASET_SAMPLES")
    if configured_root:
        candidates.append(Path(configured_root).expanduser())

    for parent in Path(__file__).resolve().parents:
        candidates.append(parent / "HKDN_Intel_tax_doc_G4_Dataset-main" / "datasets" / "samples")
        candidates.append(parent.parent / "HKDN_Intel_tax_doc_G4_Dataset-main" / "datasets" / "samples")

    dataset_root = next((path for path in candidates if path.is_dir()), None)
    if dataset_root is None:
        pytest.skip("Không tìm thấy dataset mẫu; đặt THTAX_DATASET_SAMPLES nếu muốn chạy kiểm chứng này")

    sharp_samples = list(dataset_root.rglob("page-001.png"))
    blur_samples = list(dataset_root.rglob("page-001_blur.jpg"))
    assert sharp_samples and blur_samples

    sharp_res = preprocess_image_bytes(sharp_samples[0].read_bytes(), document_id="ds-sharp", work_dir=tmp_path)
    blur_res = preprocess_image_bytes(blur_samples[0].read_bytes(), document_id="ds-blur", work_dir=tmp_path)

    assert sharp_res.sharpness_score > blur_res.sharpness_score
    assert blur_res.is_blurry is True



def test_invoice_header_retry_keeps_original_and_reads_only_missing_value(monkeypatch):
    from PIL import Image
    from app import ocr_handler
    raw = "HOA DON GTGT\nSo: 00001234"
    page = ocr_handler.OcrPageResult(1, raw, raw, len(raw), .95, True, lines=[("HOA DON GTGT", .95), ("So: 00001234", .96)])
    def retry(image, **kwargs):
        assert kwargs["psm"] == 11 and kwargs["timeout_override"] == 10
        return "Mau so: 1\nSo: 99999999", .95, [("Mau so: 1", .95),("So: 99999999", .95)]
    monkeypatch.setattr(ocr_handler, "extract_ocr_with_lines", retry)
    result = ocr_handler.recover_invoice_header(Image.new("L", (1000, 1400), 255), page)
    assert raw in result.raw_text and "Mau so: 1" in result.text
    assert "99999999" not in result.text
    assert result.preprocess_metadata["header_ocr_recovered"] == 1
