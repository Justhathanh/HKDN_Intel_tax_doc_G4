import os
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .auth import User, current_user
from .authz import client_ids_with_access, visible_document_ids
from .db import get_db
from .models import Client, Document, UserAccount, UserEngagementRole, UserSystemRole

router = APIRouter(prefix="/ai", tags=["AI assistant"])


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)


class ChatResult(BaseModel):
    label: str
    route: str
    target_id: str
    kind: str


class ChatResponse(BaseModel):
    answer: str
    results: list[ChatResult] = []
    denied_topics: list[str] = []


def _visible_client_ids(db: Session, user: User) -> set[str]:
    if user.is_admin:
        return set(db.scalars(select(Client.id)))
    return client_ids_with_access(user)


def _search_clients(db: Session, user: User, query: str) -> list[ChatResult]:
    ids = _visible_client_ids(db, user)
    if not ids:
        return []
    rows = db.scalars(
        select(Client)
        .where(
            Client.id.in_(ids),
            or_(
                Client.name.icontains(query),
                Client.tax_id.icontains(query),
                Client.id.icontains(query),
            ),
        )
        .order_by(Client.name)
        .limit(8)
    ).all()
    return [
        ChatResult(
            label=f"{row.name} — MST {row.tax_id}",
            route=f"/clients?search={quote(query)}&client_id={quote(row.id)}",
            target_id=row.id,
            kind="client",
        )
        for row in rows
    ]


def _search_documents(db: Session, user: User, query: str) -> list[ChatResult]:
    visible = visible_document_ids(user)
    rows = db.scalars(
        select(Document)
        .where(
            Document.id.in_(visible),
            or_(
                Document.original_name.icontains(query),
                Document.id.icontains(query),
                Document.sha256.icontains(query),
            ),
        )
        .order_by(Document.received_at.desc())
        .limit(8)
    ).all()
    return [
        ChatResult(
            label=f"{row.original_name} — {row.status}",
            route=f"/documents?search={quote(query)}&document_id={quote(row.id)}",
            target_id=row.id,
            kind="document",
        )
        for row in rows
    ]


def _search_accounts(db: Session, user: User, query: str) -> list[ChatResult]:
    if not user.is_admin:
        return []
    rows = db.scalars(
        select(UserAccount)
        .where(
            or_(
                UserAccount.user_id.icontains(query),
                UserAccount.display_name.icontains(query),
                UserAccount.email.icontains(query),
            )
        )
        .order_by(UserAccount.user_id)
        .limit(8)
    ).all()
    return [
        ChatResult(
            label=f"{row.user_id} — {row.display_name or 'Chưa có tên hiển thị'}",
            route=f"/permissions?search={quote(query)}&account_id={quote(row.user_id)}",
            target_id=row.user_id,
            kind="account",
        )
        for row in rows
    ]


def _restricted_topic(message: str) -> str | None:
    text = message.lower()
    account_terms = ("tài khoản", "account", "mật khẩu", "password", "role", "vai trò", "quyền")
    admin_terms = ("admin", "quản trị", "administrator")
    if any(term in text for term in account_terms) and any(term in text for term in admin_terms):
        return "account_administration"
    if any(term in text for term in account_terms):
        return "account"
    return None


def _intent_topics(message: str) -> set[str]:
    text = message.lower()
    topics = set()
    if any(term in text for term in ("khách hàng", "client", "mst", "mã số thuế", "khach hang")):
        topics.add("client")
    if any(term in text for term in ("chứng từ", "hồ sơ", "file", "document", "hóa đơn")):
        topics.add("document")
    if any(term in text for term in ("tài khoản", "account", "mật khẩu", "password", "vai trò", "role", "quyền")):
        topics.add("account")
    if not topics:
        topics.add("client")
        topics.add("document")
    return topics


def _extract_query(message: str) -> str:
    stopwords = (
        "tìm", "tìm kiếm", "cho tôi", "cho", "tôi", "khách hàng",
        "khach", "hang", "khách", "hàng",
        "chứng từ", "hồ sơ", "file", "tài khoản", "vai trò",
        "tài", "khoản", "vai", "trò",
        "về", "của", "là", "có", "được", "không",
    )
    words = message.strip().lower().split()
    kept = [word.strip("?,.!:;\"'()") for word in words]
    kept = [word for word in kept if word and word not in stopwords]
    return " ".join(kept[:12])[:255]


def _fallback_answer(message: str, results: list[ChatResult]) -> str:
    if not results:
        return "Không tìm thấy dữ liệu phù hợp trong phạm vi bạn được phép truy cập."
    labels = " • ".join(item.label for item in results[:5])
    kinds = {item.kind for item in results}
    if kinds == {"account"}:
        return f"Tìm thấy tài khoản phù hợp: {labels}. Bạn có thể chọn kết quả để mở đúng tài khoản."
    if kinds == {"document"}:
        return f"Tìm thấy chứng từ phù hợp: {labels}. Chọn kết quả để xem dòng tương ứng."
    if kinds == {"client"}:
        return f"Tìm thấy khách hàng phù hợp: {labels}. Chọn kết quả để xem dòng tương ứng."
    return f"Tìm thấy kết quả phù hợp: {labels}. Chọn kết quả để mở đúng dòng."


async def _gemini_answer(message: str, results: list[ChatResult]) -> str:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="Chưa cấu hình GEMINI_API_KEY trong .env.",
        )
    model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    candidates = [
        {"kind": item.kind, "label": item.label, "target_id": item.target_id}
        for item in results
    ]
    prompt = (
        "Bạn là trợ lý AI của hệ thống quản lý chứng từ thuế THTAX. "
        "Chỉ trả lời dựa trên dữ liệu tìm kiếm được cung cấp; không tự suy đoán. "
        "Trả lời ngắn gọn bằng tiếng Việt. Nếu không có kết quả, nói rõ không tìm thấy. "
        "Không tiết lộ dữ liệu nhạy cảm ngoài các nhãn kết quả. "
        f"Câu hỏi người dùng: {message}\n"
        f"Dữ liệu tìm kiếm hợp lệ: {candidates}"
    )
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                url,
                params={"key": api_key},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": 0.2,
                        "maxOutputTokens": 500,
                    },
                },
            )
        response.raise_for_status()
        payload = response.json()
        parts = payload.get("candidates", [{}])[0].get("content", {}).get("parts", [])
        answer = "\n".join(str(part.get("text", "")) for part in parts).strip()
        return answer or "Mình chưa tạo được câu trả lời. Hãy thử lại."
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        if status in (401, 403):
            raise HTTPException(status_code=503, detail="GEMINI_API_KEY không hợp lệ hoặc chưa được cấp quyền.") from exc
        if status == 429:
            raise HTTPException(status_code=503, detail="Gemini đã vượt hạn mức miễn phí tạm thời. Hãy thử lại sau.") from exc
        try:
            return _fallback_answer(message, results)
        except Exception:
            raise HTTPException(status_code=503, detail="Gemini hiện không phản hồi.") from exc
    except httpx.RequestError as exc:
        return _fallback_answer(message, results)


@router.post("/chat", response_model=ChatResponse)
async def ai_chat(
    body: ChatRequest,
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    query = _extract_query(body.message)
    restricted = _restricted_topic(body.message)
    denied_topics = []
    if restricted and not user.is_admin:
        denied_topics.append(restricted)
        return ChatResponse(
            answer=(
                "Bạn không có quyền truy cập thông tin tài khoản hoặc vai trò quản trị. "
                "Tôi chỉ có thể hỗ trợ tìm khách hàng và chứng từ trong phạm vi bạn được phân công."
            ),
            denied_topics=denied_topics,
        )

    topics = _intent_topics(body.message)
    results = []
    if "client" in topics:
        results.extend(_search_clients(db, user, query))
    if "document" in topics:
        results.extend(_search_documents(db, user, query))
    if "account" in topics:
        results.extend(_search_accounts(db, user, query))
    results = results[:8]
    try:
        answer = await _gemini_answer(body.message, results)
    except HTTPException as exc:
        if exc.status_code == 503:
            answer = _fallback_answer(body.message, results)
        else:
            raise
    return ChatResponse(answer=answer, results=results, denied_topics=denied_topics)
