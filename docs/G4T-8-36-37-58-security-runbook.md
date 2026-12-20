# Bàn giao Security / Evidence – Sprint 4

**Người phụ trách:** Huỳnh Tú Đô – Group 4, Intelligent Tax Document Ingestion.

**Cơ sở:** archive `G4T-main-263ba1d.zip` (commit `263ba1d`, merge PR #37). Patch dành riêng cho nền này; giữ lại đăng nhập mật khẩu, API lịch sử tiếp nhận và kết quả trích xuất hiện có.

## 1. Phần tiếp nối báo cáo tuần

| Ticket | Bằng chứng từ báo cáo và code gốc | Tiếp tục trên bản này |
|---|---|---|
| G4T-78 (PR #26) | Worker dùng SAFE_ERRORS, correlation UUID, retry/DLQ; báo cáo tuần 5: 27 passed/1 skipped, toàn repo 262 passed/11 skipped; tuần 7 ghi đã merge | Giữ nguyên cơ chế log; chặn log parser PDF thô; audit worker và kiểm tra redaction. Quyền hệ thống log thực tế còn cần người vận hành kiểm tra. |
| G4T-65 (PR #27) | Schema role, revoke/regrant, tenant và engagement; tuần 7 ghi đã merge, thiếu download/search | Bổ sung download, verify, search có RBAC; test requester/reviewer/manager/admin, revoke, cross-tenant; metadata lấy từ submission nhìn thấy được. |
| G4T-95 (PR #37) | Audit tạo client/engagement, cấp/thu hồi quyền, retry thủ công; tuần 7 chỉ có chứng cứ Swagger + PostgreSQL cho create client | Giữ contract audit cũ, chạy lại test G4T-95; audit mới cho upload, download, search, manifest, job history, worker, duplicate/failure, các record review/approve/reject. |
| G4T-8 / ST03 | Local atomic hard link; hash + timestamp + storage key; manifest mọi submission đã xử lý | Đọc/ghi giới hạn, kiểm tra hash khi ghi, chống ghi đè; backend S3/MinIO tùy chọn, object version pinned + conditional PUT + Object Lock COMPLIANCE. |
| G4T-36 / ST19 | Worker kiểm tra hash trước xử lý | Một hàm verified_read dùng chung; endpoint verify/download; audit integrity_failure; lệnh kiểm tra theo client/toàn kho; không tự sửa/xóa gốc. |
| G4T-37 / ST20 | Audit admin có sẵn nhưng chưa đầy đủ | Bổ sung metadata cố định cùng transaction; trigger PostgreSQL chặn UPDATE/DELETE/TRUNCATE, SQLite chặn UPDATE/DELETE; audit review theo ORM record; chính sách lưu và quyền ở mục 5. |
| G4T-58 / ST11.8 | Ticket không có description/AC; safety.py đã kiểm tra format, 20 MiB, 30 trang, PDF active content, XML DTD/XXE, file hỏng | Giới hạn kích thước ảnh và giải nén; kiểm tra PDF object graph (không chỉ regex), kiểm tra lại trước worker/OCR, từ chối tải bản quarantined; test hồi quy. |

**Phát hiện thêm:** Reuse idempotency key cùng tenant nhưng khác batch/actor không được replay receipt; trả 409, không lộ ID. Duplicate giữa hai pháp nhân cùng client trả 409 vì schema hiện có FK document+client+entity; quy tắc nghiệp vụ khác phải chốt với Backend/PO. File trùng giữa engagement cùng pháp nhân vẫn chia sẻ document nhưng view metadata lấy submission trong phạm vi quyền.

## 2. Các API mới và bằng chứng

- `GET /documents?q=...&limit=50&offset=0`: danh sách đúng quyền (lọc qua Submission → Batch trước phân trang; không cấp quyền chỉ vì là admin hệ thống).
- `GET /documents/{document_id}/integrity`: 200 nếu SHA-256 khớp; 409 nếu mất/bị sửa; 503 nếu storage không khả dụng. Trả `signature_status=not_verified`. Hash không chứng minh chữ ký hợp lệ hoặc dữ liệu khai thuế đúng.
- `GET /documents/{document_id}/original`: kiểm tra quyền và hash trước khi trả file; download attachment; 404 tài nguyên ngoài phạm vi; 422 nếu quarantined; 409 nếu integrity fail.
- Các API mới và upload, đọc document/manifest/job, retry có header `X-Correlation-ID` (worker dùng correlation ID của job); thêm các API vào test phân quyền đầy đủ.
- Tài liệu OpenAPI đã đồng bộ ở `docs/openapi.yaml`.

### Chạy tại máy Windows đã có Docker Desktop

Từ thư mục gốc chứa docker-compose.yml của worktree mới. Nếu chưa có .env, sao chép .env.example thành .env rồi tự đặt AUTH_JWT_SECRET (tối thiểu 32 ký tự) và mật khẩu DB dev; không commit .env. Đăng nhập mặc định bằng tài khoản/mật khẩu; Keycloak là tùy chọn. Nếu cổng DB/API đã được worktree khác sử dụng, xử lý xung đột cổng trước, không xóa volume của worktree khác.

```powershell
docker compose up -d --build api worker
docker compose ps
docker compose exec api alembic current
```

Migration `g4t37_audit_append_only` nối sau `g4t95_user_credentials`. Nếu dùng repo khác nhánh hoặc migration head khác, không chạy chồng khi chưa xem `alembic heads`. Sao lưu database trước triển khai. Không xóa volume.

Vào `http://localhost:8000/docs`, đăng nhập bằng tài khoản test có quyền thật, tạo client/engagement và batch, upload file XML/PDF mẫu. Ghi document_id và X-Correlation-ID. Dùng chức năng integrity, original, search mới. Thử lại từ requester khác, reviewer ngoài engagement, user thuộc client khác. Không thử sửa file thật; chỉ dùng dữ liệu demo.

```powershell
docker compose exec db psql -U thtax -d thtax
```

```sql
\prompt 'Correlation ID: ' cid
SELECT created_at, client_id, actor, action, entity_type, entity_id,
       after_data->>'outcome' AS outcome,
       after_data->>'error_code' AS error_code
FROM audit_logs WHERE correlation_id = :'cid'
ORDER BY created_at, id;
\q
```

Kiểm tra toàn bộ bản gốc (trusted operator only, đọc file và ghi audit, không sửa bản gốc):

```powershell
docker compose exec api python -m scripts.verify_originals
# hoặc thêm --client-id <UUID> (chỉ khách hàng được phép)
```

Lệnh trả JSON checked/failed/correlation_id; exit code 1 nếu phát hiện lỗi integrity.

## 3. MinIO/S3 và bất biến

Local mặc định để tương thích dev; worker mount kho gốc ở read-only. Local chỉ ngăn overwrite qua ứng dụng, **không phải WORM cấp lưu trữ**: owner/host admin vẫn có thể xóa/sửa. Verify phát hiện sửa/mất; không phục hồi tự động.

S3/MinIO là tùy chọn cho bản gốc mới:
1. Người quản trị tạo bucket riêng có versioning và Object Lock, đặt **default COMPLIANCE retention** với thời hạn PO đã phê duyệt (không tự áp thời hạn vào dữ liệu thật). Kiểm tra endpoint hỗ trợ conditional PUT If-None-Match và ChecksumSHA256, đọc retention/version.
2. Tạo service identity riêng cho API và worker, quyền tối thiểu. API: put có điều kiện, read version/hash, head, get bucket lock configuration/get retention; worker chỉ read version. Không cấp delete object/version, thay lock/retention hoặc sửa policy. Bật TLS, encryption at rest, backup và giám sát. Không dùng root credentials, không commit secret.
3. Đặt thông số trong môi trường hoặc .env cục bộ được gitignore (không đưa credential vào ảnh minh chứng):

```dotenv
ORIGINALS_BACKEND=s3
ORIGINALS_S3_ENDPOINT=https://your-minio-endpoint
ORIGINALS_S3_BUCKET=your-approved-evidence-bucket
AWS_DEFAULT_REGION=us-east-1
AWS_ACCESS_KEY_ID=...
AWS_SECRET_ACCESS_KEY=...
```

Với AWS S3 để endpoint rỗng và dùng credential chain thích hợp. Cả API/worker phải dùng cùng backend. Không tự fallback khi S3 lỗi; reference có version ID được pin. Bản gốc local cũ vẫn dùng local reference và volume cũ, không tuyên bố đã migrate/WORM. Cần kế hoạch migration có đối chiếu mã băm riêng. Thử trên bucket demo trước; Stubber test chỉ kiểm request/response SDK, không thay thế nghiệm thu MinIO/S3 thật.

## 4. Audit và review

Các audit mới chỉ lưu định danh, tenant, actor, outcome, UTC timestamp, correlation/job ID, trạng thái, mã lỗi allowlist, SHA-256/size khi lưu original. Không lưu bytes, filename, đường dẫn, token, free-text review, raw exception hay giá trị OCR. Sự kiện ngoài phạm vi (404/403 trên tài nguyên không được thấy) ghi security_denied log với action/correlation/error_code, không truy vấn tenant mục tiêu để tránh dò ID.

Các audit admin PR #37 giữ nguyên. Query audit raw dành cho operator được ủy quyền, không tự thêm quyền cho requester/reviewer/manager, kể cả administrator hệ thống. Lưu ý: DB role dev là owner, có thể tháo trigger; production dùng migration owner riêng, app role chỉ INSERT audit, operator read-only có giám sát, không có quyền DDL/TRUNCATE; bảo vệ backup. Không lấy audit ra làm UI demo nếu chưa có access policy được duyệt.

Review API và chuyển state nghiệp vụ chưa triển khai ở commit 263ba1d. Hook `app.audit.audit_workflow_records` ghi audit khi insert bằng ORM `ReviewChange`, `ApprovalRecord`, `StateEvent`; test commit/rollback. Nhóm Review cần import app.audit, đặt `db.info["audit_correlation_id"]` từ request (UUID server), kiểm tra quyền reviewer, hợp lệ state, cập nhật nghiệp vụ & ghi các record trong cùng transaction. Không tự Auto-approve khi OCR thành công, không cung cấp API duyệt giả. Hook không bảo đảm audit thao tác thực hiện bằng raw SQL hoặc code bypass record; cần nghiệm thu trên API Review thật khi tích hợp.

## 5. Retention và access runbook – đề xuất chờ PO

Tách ba chính sách:
- Bản gốc/Object Lock: thời hạn do PO/người phụ trách dữ liệu phê duyệt theo yêu cầu dự án. Không tự đặt đến khi được chốt.
- Audit DB: đề xuất **5 năm**, không phải quy định pháp luật hoặc quyết định cuối; không auto-delete vì append-only và chưa có chính sách archive/legal hold.
- Log vận hành: đề xuất **30 ngày** cho môi trường pilot (stdout collector), cấu hình rotation/retention tại hạ tầng sau phê duyệt.

Khi phát hiện integrity_failure: dừng download/xử lý, giữ nguyên gốc, ghi correlation và ID, thông báo operator được ủy quyền, kiểm tra kho backup/version, mở ticket incident. Chỉ khôi phục từ bản sao xác minh được với quyết định có thẩm quyền, không ghi đè bản gốc hoặc sửa audit. Ghi nhận người truy cập log, thời điểm và lý do qua hệ thống quản trị. Kiểm tra quyền và retention trên deployment thực tế, chạy verify định kỳ theo lịch PO/ops phê duyệt.

## 6. G4T-58: tiêu chí đề xuất, cần SM xác nhận

- Đúng magic/đuôi, dung lượng 20 MiB, PDF ≤30 trang, ảnh ≤5000 chiều và ≤20 triệu pixel.
- Chặn encrypted/corrupt, archive, XML DTD/entity/external, PDF active actions/embedded files; quarantined không đi worker và không tải về qua API thường.
- Re-inspect bytes đã verify trước xử lý OCR/classification; không ghi bản gốc từ bước preprocessing.
- Không tuyên bố đây là quét malware đầy đủ: cần scanner/sandbox, resource limits cấp tiến trình, thử nghiệm tài liệu đặc biệt và chốt acceptance criteria riêng.
- Không xác minh digital signature/certificate/timestamp; status not_verified đến khi PO chốt.

## 7. Kiểm thử và bàn giao

```powershell
cd backend
python -m pip install -r requirements.txt
python -m pytest -q tests/test_security_sprint4.py
python -m pytest -q
# Nếu có PostgreSQL test riêng:
$env:TEST_DATABASE_URL="postgresql+psycopg://thtax:password@localhost/testdb"
python -m pytest -q
```

**Cảnh báo:** Test suite drop/create bảng trong database test. Không chạy với DB thật/shared hoặc chứa dữ liệu quan trọng.

Xem kết quả kiểm thử trong bản bàn giao. Không đánh dấu toàn bộ Jira Done trước khi chạy CI GitHub và nghiệm thu MinIO/S3, review API, retention/quyền hạ tầng. Không tự push/merge hoặc cập nhật Jira từ bản offline.
