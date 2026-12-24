// Duyệt hồ sơ. Mã BỊA để kiểm thử agent đối soát, không phải mã dự án.
const db = require("./db");

const NGUONG_HAI_CAP = 50000000;

function duyetHoSo(hoSo, nguoiDuyet) {
  if (hoSo.trangThai === "CHO_DUYET") {
    const xong = hoSo.soTien <= NGUONG_HAI_CAP;
    db.update("HO_SO", hoSo.id, {
      trangThai: xong ? "DA_DUYET" : "DA_DUYET_CV",
      chuyenVien: nguoiDuyet.id,
    });
    return { message: "Đã duyệt cấp chuyên viên" };
  }
  if (hoSo.trangThai === "DA_DUYET_CV" && hoSo.soTien > NGUONG_HAI_CAP) {
    if (nguoiDuyet.vaiTro !== "TRUONG_PHONG") {
      return { message: "Chỉ trưởng phòng được duyệt cấp 2" };
    }
    db.update("HO_SO", hoSo.id, { trangThai: "DA_DUYET", truongPhong: nguoiDuyet.id });
    return { message: "Đã duyệt cấp trưởng phòng" };
  }
  return { message: "Hồ sơ không ở trạng thái chờ duyệt" };
}

function tuChoiHoSo(hoSo, nguoiDuyet) {
  db.update("HO_SO", hoSo.id, { trangThai: "TU_CHOI", nguoiTuChoi: nguoiDuyet.id });
  return { message: "Đã từ chối hồ sơ" };
}

module.exports = { duyetHoSo, tuChoiHoSo };
