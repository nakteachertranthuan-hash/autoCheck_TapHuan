# autoCheck_TapHuan
Dùng cho việc tự động kiểm tra bài học trực tuyến.

Trang đăng nhập có thể hiện thông báo "Hỗ trợ khách hàng"; chương trình sẽ
chọn "Tôi đã hiểu" trước khi tiếp tục. Nếu Telegram trả lỗi, xem mã HTTP và
mô tả trong log Actions; kiểm tra `TELEGRAM_TOKEN` và `TELEGRAM_CHAT_ID` nếu
cấu hình sai. Khóa học mới chỉ được ghi vào Google Sheets sau khi gửi thành công.

Google Sheets lưu thêm `NgayKetThuc`, `TiLeHoc`, `LanThongBaoCuoi` và `STATUS`
(cột cuối). `STATUS` là `RẤT GẤP` nếu còn tối đa 3 ngày hoặc đã quá hạn,
`GẤP` nếu còn 4–7 ngày, và `BÌNH THƯỜNG` nếu còn hơn 7 ngày. Các khóa chưa
hoàn thành được nhắc lại qua Telegram sau ít nhất 24 giờ; khóa đã hoàn thành
100% không được nhắc lại. Lịch quét tự động chạy mỗi ngày.

Khi lỗi đăng nhập, ảnh `debug-screenshot` được đính kèm vào lần chạy Actions.
Ảnh có thể chứa thông tin tài khoản; chỉ chia sẻ với người được phép.
