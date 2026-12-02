# THTAX – Frontend Pilot

Bản demo giao diện 4 vai trò. Chọn role trên màn hình đầu, đăng xuất để đổi role. Không phải xác thực thật. Không dùng với dữ liệu thật.

## Cài đặt
Sao lưu frontend hiện tại, giải nén ZIP vào frontend (src và package.json cùng cấp). Chạy `npm.cmd install`, `npm.cmd run build`, `npm.cmd run dev` trong frontend. Mở URL Vite hiển thị.

## Thay đổi
- src/app/App.jsx: giao diện demo, dashboard, menu, kiểm tra route theo role.
- src/auth/permissions.js: ma trận menu đề xuất.
- src/styles/portal.css: giao diện responsive.
- Giữ nguyên LegacyApp.jsx, uploadDocument.ts và các file cũ. LegacyApp không được mount trong demo vì dùng header phát triển và tạo khách hàng mới.
- Upload demo chỉ kiểm tra file tại máy; nút gửi bị khóa. Các bảng không chứa dữ liệu giả.

## Còn thiếu
API xác thực, danh sách công ty Pilot, client/engagement scope, batch, upload thật, OCR, review, audit, retry, báo cáo. Backend phải xác thực và kiểm tra quyền mọi request. Không dùng role chọn từ UI để cấp quyền thực tế. Chưa build được trong môi trường tạo ZIP do thiếu dependency npm cache.
