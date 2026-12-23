# Đặc tả yêu cầu phần mềm: Hệ thống hồ sơ một cửa (tài liệu BỊA để kiểm thử)

## 1. Phân hệ Hồ sơ một cửa

### 1.1. Lưu hồ sơ
Khi cán bộ bấm nút Lưu, hệ thống kiểm tra Họ tên và Số CCCD là bắt buộc nhập; thiếu thì báo "Vui lòng nhập đủ thông tin bắt buộc". Lưu thành công thì báo "Lưu hồ sơ thành công".

### 1.2. Tra cứu hồ sơ
Cán bộ tra cứu hồ sơ theo mã hồ sơ và trạng thái. Kết quả phân trang 20 dòng mỗi trang.

### 1.3. Duyệt hồ sơ
Hồ sơ có số tiền trên 50.000.000 đồng phải được chuyên viên duyệt rồi trưởng phòng duyệt (hai cấp); hồ sơ từ 50.000.000 đồng trở xuống chỉ cần chuyên viên duyệt. Khi từ chối hồ sơ, người duyệt phải nhập lý do từ chối.

### 1.4. Xoá hồ sơ
Chỉ được xoá hồ sơ ở trạng thái Nháp. Trước khi xoá, hệ thống hỏi "Bạn có chắc muốn xoá?".

### 1.5. Hiệu năng tra cứu
Thời gian phản hồi của chức năng tra cứu hồ sơ dưới 3 giây với 100 người dùng đồng thời.

## 2. Phân hệ Báo cáo

### 2.1. Báo cáo thống kê tháng
Lãnh đạo xuất báo cáo thống kê số hồ sơ tiếp nhận, đã duyệt, bị từ chối theo tháng ra tệp Excel.
