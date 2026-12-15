# Hợp đồng LLM gateway v1 (chuẩn API VNPT)

**Phiên bản 1.2.0** (12/12/2026, CR-contract-llmgw-471-on-b4): B4 trả 502 `LLMGW-471` khi nhà cung cấp từ chối khoá của kết nối lúc đang chạy (trước đây rơi vào `LLMGW-502`); agent không thử lại mã này. Thay đổi của 1.1.0 (CR-03) ở bảng lịch sử bên dưới. Đặc tả: [openapi.yaml](openapi.yaml).

- **G1, G2:** nền tảng mở / đóng phiên LLM cho một lần thử của lượt chạy (cổng 9310, token client Keycloak). `sessionKey = {commandId}-{attempt}`; trước khi mở phiên của lần thử n+1, nền tảng G2 phiên của lần thử n.
- **G3:** agent thêm thuật ngữ chặn DLP (cổng 9311, `runToken`).
- **G4 (1.1.0):** nền tảng kiểm tra kết nối AI — lấy danh sách mô hình từ nhà cung cấp, gọi thử một lần, trả kết quả từng bước (cổng 9310, như G1). Dùng cho nút "Kiểm tra kết nối" (SRS V1.9 mục 2.2.3).
- **B4:** agent gọi mô hình AI, REST hoặc SSE (cổng 9311, `runToken`). Khoá bị nhà cung cấp từ chối lúc đang chạy → 502 `LLMGW-471`, không thử lại (1.2.0).
- Mọi phản hồi là `ApiResponse<T>` có `transactionId`. Luồng SSE: mỗi sự kiện là một `ApiResponse<T>`; luồng kết thúc bằng đúng một `message_end` hoặc `error`. Bảng mã `LLMGW-*` ở đầu `openapi.yaml`.

Lịch sử phiên bản:

| Bản | Ngày | Thay đổi |
|---|---|---|
| 1.0.0 | 11/12/2026 (CR-01) | Ra đời từ API phiên `llm-gateway-session` 1.2.0 (giữ nội dung, sửa mô tả, `transactionId` theo Snowflake) và mục B4 của `agent-a2a/v1` ≤ 1.6.0 (đổi sang chuẩn VNPT). Hai bản cũ lưu trữ ngoài bộ đầu vào (`luu-tru/khong-dung-cho-engine-20261211/hop-dong-cu/`). |
| 1.1.0 | 11/12/2026 (CR-03) | Thêm G4 `POST /internal/v1/connection-tests` (`postConnectionTest`), mã `LLMGW-471`, `LLMGW-472`. `sessionKey = {commandId}-{attempt}` (bỏ dạng chỉ số phương án dự phòng `0–2`; đổi nghĩa trong v1 theo quyết định chủ dự án CR-03 vì chưa có bản cài nào theo 1.0.0), G2 trước khi mở phiên lần thử kế tiếp và khi agent trả `-32005`. Ghi rõ: thời gian chờ REST ≥ 960 giây qua ingress với `claude_cli`, trần lượt gọi AI đồng thời toàn hệ thống chỉ áp cho cách 1, DLP gateway không dò dữ liệu cá nhân (agent tự che). Tách schema `CredentialEnvelope` dùng chung G1, G4 (không đổi nội dung). |
| 1.2.0 | 12/12/2026 (CR-contract-llmgw-471-on-b4) | **B4** `POST /api/v1/messages`: nhà cung cấp trả 401 / 403 (khoá / token của kết nối sai, hết hạn, bị thu hồi) lúc đang chạy → 502 `LLMGW-471` (trước đây 502 `LLMGW-502`), agent không thử lại, báo lỗi lượt; nền tảng hiện `MSG-12` và chuyển kết nối sang Lỗi xác thực (SRS V1.9 mục 2.2.3.1.3 tình huống 4). `LLMGW-471` không còn "chỉ trong kết quả G4"; G4 giữ nguyên. Cùng mã HTTP 502, schema không đổi, thêm ví dụ phản hồi 502 của B4. Agent 1.1.0 không phải đổi code (coi 502 là lỗi tạm thì thử lại có giới hạn rồi báo lỗi). |

Hợp đồng A2A đi kèm: [`../../agent-a2a/v1`](../../agent-a2a/v1/) 1.8.0 (`execution.wire = vnpt_llm_v1`).

Quy tắc phiên bản: thêm trường tuỳ chọn hoặc API mới → MINOR; đổi / bỏ trường, đổi nghĩa → `v2`.
