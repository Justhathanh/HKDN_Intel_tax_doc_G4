"""Mã lỗi thống nhất của API; frontend dựa vào error_code để hiển thị."""
from fastapi import Request
from fastapi.responses import JSONResponse

ERRORS: dict[str, tuple[int, str]] = {
    "original_storage_unavailable": (503, "Kho bản gốc tạm thời không khả dụng."),
    "image_too_large": (422, "Kích thước ảnh vượt giới hạn cho phép."),
    "original_tampered": (409, "Mã băm bản gốc không khớp; đã dừng truy cập."),
    "original_missing": (409, "Không tìm thấy bản gốc trong kho lưu trữ."),
    "original_storage_conflict": (500, "Không thể xác minh kho lưu bản gốc."),
    "duplicate_entity_conflict": (409, "Tài liệu trùng thuộc pháp nhân khác trong khách hàng."),
    "duplicate_tax_id": (409, "Mã số thuế đã tồn tại trong khách hàng."),
    "unauthenticated": (401, "Bạn chưa đăng nhập."),
    "forbidden": (403, "Bạn không có quyền thực hiện thao tác này."),
    "not_found": (404, "Không tìm thấy dữ liệu hoặc bạn không có quyền truy cập."),
    "entity_selection_required": (400, "Khách hàng có nhiều pháp nhân; cần chỉ định entity_id khi tạo batch."),
    "empty_file": (400, "Chưa có file hoặc file rỗng."),
    "missing_idempotency_key": (400, "Thiếu header Idempotency-Key."),
    "invalid_idempotency_key": (400, "Idempotency-Key không hợp lệ (tối đa 128 ký tự)."),
    "idempotency_key_conflict": (409, "Idempotency-Key này đã được dùng cho một file khác."),
    "job_not_retryable": (409, "Chỉ có thể thử lại thủ công các job đang ở trạng thái dead_letter."),
    "file_too_large": (413, "File vượt quá giới hạn 20 MiB."),
    "unsupported_format": (415, "Định dạng không được hỗ trợ. Chỉ nhận PDF, JPG, PNG, XML."),
    "archive_not_supported": (415, "Không nhận file nén."),
    "extension_content_mismatch": (415, "Đuôi file không khớp nội dung; file đã được cách ly."),
    "too_many_pages": (422, "PDF vượt quá 30 trang."),
    "corrupt_file": (422, "File bị hỏng, không đọc được."),
    "password_protected": (422, "File có mật khẩu, không xử lý được."),
    "active_content": (422, "File chứa nội dung thực thi; file đã được cách ly."),
    "unsafe_xml": (422, "XML có cấu trúc không an toàn; file đã được cách ly."),
    "quarantined": (422, "File này đang bị cách ly."),
    "no_tax_entity": (409, "Khách hàng chưa có pháp nhân đang hoạt động để tạo batch."),
    "engagement_exists": (409, "Engagement này đã tồn tại trong khách hàng."),
    "engagement_closed": (409, "Engagement đã đóng; không nhận lô, chứng từ mới hay thay đổi thông tin."),
    "invalid_engagement_code": (400, "Mã engagement không hợp lệ."),
    "role_already_granted": (409, "Người dùng đã có vai trò đang hiệu lực trong engagement này."),
    "user_exists": (409, "Tên tài khoản đã tồn tại."),
    "email_in_use": (409, "Email này đã được gán cho tài khoản khác."),
    "conflict": (409, "Dữ liệu đã thay đổi đồng thời. Vui lòng tải lại và thử lại."),
    "invalid_account": (400, "Thông tin tài khoản hoặc phạm vi phân quyền không hợp lệ."),
    "credential_operator_only": (403, "Mật khẩu chỉ được cấp bởi người vận hành độc lập hoặc hệ thống xác thực."),
    "system_role_operator_only": (403, "Role administrator chỉ được cấp/thu hồi bằng công cụ vận hành."),
    "invalid_credentials": (401, "Tên đăng nhập hoặc mật khẩu không chính xác."),
    "password_change_required": (403, "Bạn phải đổi mật khẩu tạm thời trước khi sử dụng hệ thống."),
    "password_change_not_required": (409, "Tài khoản hiện không yêu cầu đổi mật khẩu."),
    "password_must_be_different": (400, "Mật khẩu mới phải khác mật khẩu tạm thời."),
    "email_service_unavailable": (503, "Dịch vụ email đặt lại mật khẩu chưa được cấu hình hoặc đang tạm thời không khả dụng."),
    "invalid_reset_request": (409, "Yêu cầu đặt lại mật khẩu không còn hợp lệ."),
    "invalid_reset_token": (400, "Mã đặt lại mật khẩu không hợp lệ, đã hết hạn hoặc đã được sử dụng."),
    "invalid_reset_password": (400, "Mật khẩu mới phải có từ 12 đến 128 ký tự."),
    "review_not_allowed": (409, "Hồ sơ không ở bước review (đã gửi Manager, đã duyệt hoặc không thuộc queue nào)."),
    "submission_not_deletable": (409, "Chỉ upload bị từ chối kỹ thuật và chưa tạo tài liệu mới được chuyển vào thùng rác."),
    "review_blocked": (409, "Hồ sơ còn kiểm tra chặn chưa đạt hoặc lỗi xử lý; cần sửa trước khi gửi Manager."),
    "nothing_to_approve": (409, "Không có hồ sơ nào đủ điều kiện duyệt (chưa review xong, còn lỗi chặn hoặc tự duyệt)."),
    "google_sheets_not_configured": (503, "Google Sheets chưa được cấu hình."),
    "google_oauth_not_linked": (409, "Hãy liên kết tài khoản Google trước khi xuất."),
    "google_oauth_reconnect_required": (409, "Phiên Google đã hết hạn. Hãy liên kết lại."),
    "google_oauth_invalid_state": (400, "Phiên liên kết Google không hợp lệ hoặc đã hết hạn."),
    "google_oauth_failed": (400, "Không thể xác minh tài khoản hoặc quyền Google."),
    "google_oauth_scope_missing": (400, "Bạn chưa cấp quyền truy cập tệp Google Drive do THTAX tạo. Hãy liên kết lại và chọn quyền này."),
    "google_oauth_account_mismatch": (409, "Tài khoản Google không khớp hoặc đã liên kết với người dùng khác."),
    "invalid_sheet_name": (422, "Invalid or reserved Google Sheets tab name."),
    "export_not_allowed": (409, "Chỉ export được hồ sơ đã được Manager duyệt (APPROVED)."),
    "nothing_to_export": (409, "Lô chưa có hồ sơ nào được Manager duyệt để export."),
    "reason_required": (422, "Cần ghi lý do."),
    "resubmit_not_allowed": (409, "Chỉ gửi lại được hồ sơ do chính bạn gửi và đang bị trả về (NEEDS_RESUBMISSION)."),
    "invalid_replacement": (409, "Hồ sơ thay thế phải do chính bạn gửi, cùng khách hàng và engagement, chưa bị thay thế hay duyệt."),
    "invalid_field_value": (422, "Giá trị không đúng kiểu dữ liệu của trường; xem `details`."),
    "invalid_role": (400, "Role không hợp lệ. Chỉ nhận requester, reviewer, engagement_manager."),
    "invalid_ledger": (422, "Bảng kê CSV không đúng cấu trúc hoặc có dòng dữ liệu không hợp lệ."),
    "invalid_tax_rule": (422, "Thông tin phiên bản quy tắc kiểm tra không hợp lệ."),
}


class ApiError(Exception):
    def __init__(self, code: str, submission_id: str | None = None, document_id: str | None = None,
                 details: dict | None = None):
        self.code, self.submission_id, self.document_id = code, submission_id, document_id
        self.details = details  # G4T-103: chỉ có ở lỗi cần chỉ rõ trường (invalid_field_value)
        self.correlation_id: str | None = None  # đặt khi lỗi đã được ghi audit (G4T-95)


async def api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
    status, message = ERRORS[exc.code]
    headers = {"X-Correlation-ID": exc.correlation_id} if exc.correlation_id else None
    content = {"error_code": exc.code, "message": message,
               "submission_id": exc.submission_id, "document_id": exc.document_id}
    if exc.details:
        content["details"] = exc.details
    return JSONResponse(status_code=status, headers=headers, content=content)
