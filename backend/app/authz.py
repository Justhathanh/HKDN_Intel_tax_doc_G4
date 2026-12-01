"""Kiểm tra quyền truy cập theo tài nguyên, dùng chung cho mọi API (G4T-94, RFP SEC 01).

Nguyên tắc:
- Phạm vi lấy từ CHÍNH tài nguyên trong database (client_id của batch, document, job), không lấy từ giá trị
  người gọi gửi trong URL hay body.
- Tài nguyên không tồn tại và tài nguyên của khách hàng khác trả CÙNG một lỗi 404 `not_found`, cùng nội dung,
  để không lộ dữ liệu của khách hàng khác có tồn tại hay không (chống IDOR).
- 401 `unauthenticated`: chưa đăng nhập. 403 `forbidden`: đã thấy được tài nguyên nhưng không có quyền làm
  thao tác đó; dành cho kiểm tra role khi có bảng phân quyền (G4T-65), hiện chưa API nào dùng.

Giới hạn hiện tại: `user.client_ids` vẫn lấy từ header `X-Client-Ids` do người gọi tự khai (auth.py). Khi có
bảng gán quyền theo client/engagement (PR #27, G4T-65), chỉ cần đổi nguồn của `user.client_ids` và thêm kiểm tra
engagement ở đây; các API đã đi qua module này không phải sửa lại.
"""
from typing import TypeVar

from sqlalchemy.orm import Session

from .auth import User
from .errors import ApiError
from .models import Client

T = TypeVar("T")


def require_client(user: User, client_id: str | None) -> None:
    """Người dùng phải có quyền trên khách hàng này; không thì 404 như không tồn tại."""
    if not client_id or client_id not in user.client_ids:
        raise ApiError("not_found")


def scoped(db: Session, user: User, model: type[T], resource_id: str) -> T:
    """Đọc một tài nguyên thuộc phạm vi khách hàng của người dùng, hoặc 404.

    Mọi API nhận ID trong URL (batch, document, job, client) phải lấy tài nguyên qua hàm này.
    """
    obj = db.get(model, resource_id)
    if obj is None:
        raise ApiError("not_found")
    client_id = obj.id if model is Client else getattr(obj, "client_id", None)
    require_client(user, client_id)
    return obj
