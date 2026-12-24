// Màn hình hồ sơ một cửa. Mã BỊA để kiểm thử agent đối soát, không phải mã dự án.
const db = require("./db");

const PAGE_SIZE = 50;

function luuHoSo(hoSo) {
  if (!hoSo.hoTen || !hoSo.soCccd) {
    return notify("Vui lòng nhập đủ thông tin bắt buộc");
  }
  db.insert("HO_SO", { ...hoSo, trangThai: "NHAP" });
  return notify("Lưu hồ sơ thành công");
}

function traCuuHoSo(tuNgay, denNgay, trangThai, trang) {
  // lọc theo khoảng ngày tiếp nhận và trạng thái
  return db.query(
    "SELECT * FROM HO_SO WHERE NGAY_TIEP_NHAN BETWEEN ? AND ? AND TRANG_THAI = ?",
    [tuNgay, denNgay, trangThai],
    { offset: (trang - 1) * PAGE_SIZE, limit: PAGE_SIZE }
  );
}

function xoaHoSo(id) {
  if (!confirmBox("Bạn có chắc muốn xoá?")) {
    return null;
  }
  db.remove("HO_SO", id);
  return notify("Đã xoá hồ sơ");
}

function notify(message) {
  return { message };
}

function confirmBox(message) {
  return window.confirm(message);
}

module.exports = { luuHoSo, traCuuHoSo, xoaHoSo };
