"""Tiền xử lý ảnh đầu vào cho OCR (G4T-63 / ST09).

Tuân thủ Acceptance Criteria ST09:
- Không chỉnh sửa file gốc; mọi thao tác xoay/resize/denoise chỉ chạy trên working copy.
- Kiểm tra orientation, độ phân giải và độ sắc nét (chất lượng ảnh).
- Giới hạn kích thước và tài nguyên xử lý.
- Lưu metadata thao tác gắn với document_id (bảng document_files + extraction_runs).
- Trả cảnh báo rõ ràng (ảnh mờ/kém chất lượng) hoặc lỗi cố định (ảnh hỏng/quá khổ).
"""
from __future__ import annotations

import hashlib
import io
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps, UnidentifiedImageError
from sqlalchemy.orm import Session

from .domain_models import DocumentFile
from .jobs import JobError
from .models import Document

PREPROCESSOR_NAME = "pillow_ocr_preprocessor"
PREPROCESSOR_VERSION = "1.1.0"

# Giới hạn tài nguyên an toàn cho Worker
MAX_IMAGE_BYTES = 20 * 1024 * 1024  # 20 MB
MAX_IMAGE_DIMENSION = 5000  # px mỗi cạnh
MAX_TOTAL_PIXELS = 20_000_000  # 20 megapixels
MIN_TARGET_WIDTH = 1000  # Phóng to ảnh nhỏ hơn ngưỡng này để OCR đọc rõ
SHARPNESS_WARNING_THRESHOLD = 1000.0  # # Ảnh nét > 2000, ảnh mờ < 1000

SUPPORTED_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/jpg", "image/webp", "image/tiff"})


@dataclass
class PreprocessResult:
    working_image: Image.Image = field(repr=False)
    working_bytes: bytes = field(repr=False)
    working_sha256: str
    working_size_bytes: int
    original_width: int
    original_height: int
    processed_width: int
    processed_height: int
    exif_transposed: bool
    skew_angle: float
    resized: bool
    denoised: bool
    sharpness_score: float
    is_blurry: bool
    working_copy_path: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_metadata(self) -> dict:
        data = asdict(self)
        data.pop("working_image", None)
        data.pop("working_bytes", None)
        data["preprocessor"] = f"{PREPROCESSOR_NAME}:{PREPROCESSOR_VERSION}"
        return data

def _compute_sharpness(gray_img: Image.Image) -> float:
    """Ước lượng độ sắc nét bằng phương sai bộ lọc Laplacian 3x3 (không cần OpenCV)."""
    sample = gray_img.copy()
    sample.thumbnail((800, 800))
    laplacian = sample.filter(
        ImageFilter.Kernel(
            size=(3, 3),
            kernel=(0, 1, 0, 1, -4, 1, 0, 1, 0),
            scale=1,
            offset=128,
        )
    )
    pixels = list(laplacian.getdata())
    if not pixels:
        return 0.0
    mean = sum(pixels) / len(pixels)
    variance = sum((p - mean) ** 2 for p in pixels) / len(pixels)
    return round(variance, 2)
def _laplacian_sharpness(gray_img: Image.Image) -> float:
    sample = gray_img.copy()
    sample.thumbnail((800, 800))
    laplacian = sample.filter(
        ImageFilter.Kernel(
            size=(3, 3),
            kernel=(0, 1, 0, 1, -4, 1, 0, 1, 0),
            scale=1,
            offset=128,
        )
    )
    pixels = list(laplacian.getdata())
    if not pixels:
        return 0.0
    mean = sum(pixels) / len(pixels)
    variance = sum((p - mean) ** 2 for p in pixels) / len(pixels)
    return round(variance, 2)

def _horizontal_projection_score(gray_img: Image.Image) -> float:
    """Tính phương sai tổng độ tối theo từng dòng ngang; dòng chữ càng thẳng điểm càng cao."""
    w, h = gray_img.size
    if w == 0 or h == 0:
        return 0.0
    # Đảo màu nhẹ & lấy ngưỡng chữ đậm để bỏ qua nền giấy xám
    pixels = list(gray_img.getdata())
    row_scores: list[float] = []
    for y in range(0, h, 2):  # Lấy mẫu cách dòng để tăng tốc gấp đôi
        offset = y * w
        row = pixels[offset : offset + w]
        ink = sum(255 - p for p in row if p < 200)
        row_scores.append(ink / float(w))
    if not row_scores:
        return 0.0
    mean = sum(row_scores) / len(row_scores)
    return sum((s - mean) ** 2 for s in row_scores) / len(row_scores)


def _auto_deskew(gray_img: Image.Image) -> tuple[Image.Image, float]:
    """Tự động dựng đứng ảnh nằm ngang (90°) và nắn thẳng góc nghiêng (-12°..+12°)."""
    probe = gray_img.copy()
    probe.thumbnail((450, 450))
    total_angle = 0.0

    # Bước 1: Kiểm tra xem chữ đang nằm ngang (0°) hay dựng dọc (90°)
    score_0 = _horizontal_projection_score(probe)
    probe_90 = probe.rotate(90, expand=True, fillcolor=255)
    score_90 = _horizontal_projection_score(probe_90)
    if score_90 > score_0 * 1.25:
        gray_img = gray_img.rotate(90, expand=True, fillcolor=255)
        probe = probe_90
        total_angle += 90.0

    # Bước 2: Tìm góc nghiêng tinh trong khoảng [-12.0, +12.0] độ
    best_angle = 0.0
    best_score = _horizontal_projection_score(probe)

    if score > best_score:
            best_score = score
            best_angle = angle

    for angle in [round(best_angle + step * 0.3, 2) for step in range(-4, 5)]:
        if angle == 0.0:
            continue
        rotated = probe.rotate(angle, resample=Image.Resampling.BILINEAR, expand=False, fillcolor=255)
        score = _horizontal_projection_score(rotated)
        if score > best_score:
            best_score = score
            best_angle = angle

    base_score = _horizontal_projection_score(probe)
    if abs(best_angle) >= 0.5 and best_score > base_score * 1.03:
        gray_img = gray_img.rotate(best_angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255)
        total_angle = round(total_angle + best_angle, 2)

    return gray_img, total_angle


def preprocess_image_bytes(
    data: bytes,
    *,
    document_id: str,
    work_dir: str | Path | None = None,
    page_number: int = 1,
) -> PreprocessResult:
    """Tạo working copy sạch từ bytes ảnh gốc mà không làm thay đổi dữ liệu gốc."""
    if not data:
        raise JobError("corrupted_image")
    if len(data) > MAX_IMAGE_BYTES:
        raise JobError("image_too_large")
    
    prev_max_pixels = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = MAX_TOTAL_PIXELS

    try:
        try:
            with Image.open(io.BytesIO(data)) as raw_img:
                raw_img.verify()
            img = Image.open(io.BytesIO(data))
            img.load()
        except Image.DecompressionBombError as exc:
            raise JobError("image_too_large") from exc
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise JobError("corrupted_image") from exc

        orig_w, orig_h = img.size
        if orig_w <= 0 or orig_h <= 0:
            raise JobError("corrupted_image")
        if orig_w > MAX_IMAGE_DIMENSION or orig_h > MAX_IMAGE_DIMENSION or (orig_w * orig_h) > MAX_TOTAL_PIXELS:
            raise JobError("image_too_large")

        warnings: list[str] = []

    # 1. Kiểm tra & chuẩn hóa hướng ảnh theo EXIF
    transposed_img = ImageOps.exif_transpose(img)
    exif_transposed = transposed_img.size != img.size
    working = transposed_img.convert("L")  # Grayscale chuẩn cho OCR

    # 2. Kiểm tra độ phân giải (phóng to nếu ảnh quá nhỏ)
    resized = False
    w, h = working.size
    if w < MIN_TARGET_WIDTH:
        scale = MIN_TARGET_WIDTH / float(w)
        new_w = int(round(w * scale))
        new_h = int(round(h * scale))
        if new_w <= MAX_IMAGE_DIMENSION and new_h <= MAX_IMAGE_DIMENSION:
            working = working.resize((new_w, new_h), Image.Resampling.LANCZOS)
            resized = True
            warnings.append("low_resolution_upscaled")

    # 3. Tự động nắn thẳng góc nghiêng (auto-deskew)
        working, skew_angle = _auto_deskew(working)
        if abs(skew_angle) >= 0.5:
            warnings.append("auto_deskewed")

    # 4. Đánh giá độ sắc nét (Laplacian variance)
        sharpness = _laplacian_sharpness(working)
        is_blurry = sharpness < SHARPNESS_WARNING_THRESHOLD
        if is_blurry:
            warnings.append("low_image_quality_blur")

    # 5. Khử nhiễu nhẹ & cân bằng tương phản
        working = working.filter(ImageFilter.MedianFilter(size=3))
        working = ImageOps.autocontrast(working, cutoff=1)
        denoised = True

    buf = io.BytesIO()
        working.save(buf, format="PNG", optimize=True)
        out_bytes = buf.getvalue()

        out_path_str: str | None = None
        if work_dir is not None:
            doc_dir = Path(work_dir) / (document_id or "tmp")
            doc_dir.mkdir(parents=True, exist_ok=True)
            out_path = doc_dir / f"page-{page_number:03d}_preprocessed.png"
            out_path.write_bytes(out_bytes)
            out_path_str = str(out_path)

        proc_w, proc_h = working.size
        return PreprocessResult(
            working_image=working,
            working_bytes=out_bytes,
            working_sha256=hashlib.sha256(out_bytes).hexdigest(),
            working_size_bytes=len(out_bytes),
            original_width=orig_w,
            original_height=orig_h,
            processed_width=proc_w,
            processed_height=proc_h,
            exif_transposed=exif_transposed,
            skew_angle=skew_angle,
            resized=resized,
            denoised=denoised,
            sharpness_score=sharpness,
            is_blurry=is_blurry,
            working_copy_path=out_path_str,
            warnings=warnings,
        )
    finally:
        Image.MAX_IMAGE_PIXELS = prev_max_pixels


def record_working_artifact(
    db: Session,
    document: Document,
    result: PreprocessResult,
    *,
    page_number: int = 1,
) -> DocumentFile:
    """Lưu metadata của bản sao làm việc vào bảng document_files gắn với document_id."""
    file_role = f"ocr_working_p{page_number}"
    existing = (
        db.query(DocumentFile)
        .filter(
            DocumentFile.document_id == document.id,
            DocumentFile.file_role == file_role,
        )
        .order_by(DocumentFile.version_no.desc())
        .first()
    )
    next_version = (existing.version_no + 1) if existing else 1

    artifact = DocumentFile(
        client_id=document.client_id,
        document_id=document.id,
        file_role=file_role,
        storage_key=f"work/{document.id}/v{next_version}/page-{page_number:03d}_preprocessed.png",
        file_name=f"page-{page_number:03d}_preprocessed.png",
        mime_type="image/png",
        size_bytes=result.working_size_bytes,
        sha256=result.working_sha256,
        version_no=next_version,
        created_by=f"{PREPROCESSOR_NAME}:{PREPROCESSOR_VERSION}",
        metadata_json=result.to_metadata(),
    )
    db.add(artifact)
    db.flush()
    return artifact