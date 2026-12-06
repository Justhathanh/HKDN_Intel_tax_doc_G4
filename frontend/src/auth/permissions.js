export const roles = {
 administrator:{label:'Quản trị viên',menus:['users','permissions','clients','jobs','audit','security']},
 requester:{label:'Nhân viên gửi chứng từ',menus:['clients','batches','upload','documents','jobs']},
 reviewer:{label:'Nhân viên kiểm duyệt',menus:['documents','review','jobs']},
 engagement_manager:{label:'Quản lý dịch vụ',menus:['clients','engagements','batches','documents','jobs','reports']}
};
export const pages={users:'Quản lý tài khoản',permissions:'Phân quyền',clients:'Khách hàng',jobs:'Lịch sử xử lý',audit:'Audit Logs',security:'Security',batches:'Hồ sơ thuế',upload:'Tiếp nhận chứng từ',documents:'Danh sách chứng từ',review:'Kiểm duyệt & OCR',engagements:'Quản lý Engagement',reports:'Báo cáo'};
