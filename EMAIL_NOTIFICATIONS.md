# Gửi thông báo qua email

Ứng dụng chỉ gửi thông báo qua email. Người nhận chỉ cần có địa chỉ email;
không cần cài ứng dụng hay bật quyền thông báo trên thiết bị.

Python sử dụng thư viện chuẩn để kết nối SMTP, không cần cài thư viện gửi mail.
Tuy vậy, máy chủ vẫn cần một hộp thư gửi và dịch vụ SMTP được nhà cung cấp email
cấp. Trình duyệt không thể tự gửi email nếu không có máy chủ gửi thư.

## Cấu hình máy chủ

Đặt các biến môi trường sau trên máy đang chạy `server.py` hoặc trên nhà cung cấp
hosting:

- `SMTP_HOST`: địa chỉ máy chủ SMTP của hộp thư gửi.
- `SMTP_PORT`: thường là `587` cho STARTTLS hoặc `465` cho SSL/TLS.
- `SMTP_USERNAME` và `SMTP_PASSWORD`: thông tin đăng nhập SMTP. Gmail cần dùng
  App Password, không dùng mật khẩu đăng nhập thông thường.
- `SMTP_FROM_EMAIL`: địa chỉ gửi được nhà cung cấp cho phép.
- `SMTP_FROM_NAME`: tên người gửi, tùy chọn.
- `SMTP_USE_SSL=true`: chỉ bật khi dùng cổng `465`; cổng `587` tự dùng STARTTLS.
- `HOST=0.0.0.0`: dùng trên hosting để máy chủ truy cập được; chạy nội bộ mặc
  định dùng `127.0.0.1`.
- `PORT`: cổng chạy web, mặc định `8000`.

Không nhập mật khẩu hộp thư vào trình duyệt và không ghi các bí mật này vào mã
nguồn. Chúng chỉ được lưu trong cấu hình bảo mật của máy chủ.

## Cách sử dụng

1. Khởi động ứng dụng sau khi đã cấu hình SMTP.
2. Thêm địa chỉ email vào từng thành viên trong danh sách.
3. Nút **Gửi email người nộp** gửi thư ngay; yêu cầu làm lại cũng tự gửi email.
4. Máy chủ gửi email nhắc trước deadline 24 giờ và khi đến hạn, nếu thành viên
   chưa có bài nộp đúng hạn.

Máy chủ phải đang chạy để gửi email nhắc deadline. Dữ liệu công việc vẫn nằm
trong localStorage của trình duyệt; hiện chưa đồng bộ giữa nhiều thiết bị.
Email chưa được xác minh, nên hãy nhập đúng địa chỉ người nhận.

API yêu cầu cùng nguồn trang, chỉ gửi tới email đã gắn với công việc được đồng
bộ và giới hạn số thư mỗi địa chỉ/IP. Đây không thay thế đăng nhập; nếu đưa web
lên Internet công khai, cần thêm tài khoản người dùng để chống giả mạo yêu cầu
mạnh hơn.

Nếu thư chưa đến, kiểm tra thư mục Spam/Thư rác và xác nhận nhà cung cấp SMTP
cho phép gửi bằng `SMTP_FROM_EMAIL`. API báo gửi thành công khi máy chủ SMTP
chấp nhận thư; việc thư vào Inbox còn tùy bộ lọc và nhà cung cấp email người nhận.
