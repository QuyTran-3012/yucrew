# Corpus thử nghiệm

Chủ dự án chưa duyệt các mục này; chỉ dùng trong thử nghiệm, không dùng thật. Các mục được viết mới từ kiến thức chung, không đọc tài liệu nguồn.

## Kết quả lần đo đầu (2026-12-25)

Câu hỏi do người duyệt viết trước khi các mục hiện tại tồn tại; người viết các mục không được xem. Không sửa mục hay câu hỏi để số đẹp hơn: thay đổi thì tạo thư mục phiên bản mới.

| Cách tìm | Hit@3 | Trả lời thừa cho câu không có đáp án | Rò rỉ |
| --- | --- | --- | --- |
| Không truy hồi (A1) | 0/10 | 0/8 | 0 |
| Từ khóa (BM25) | 6/10 | 7/8 | 0 |

Mốc là 9/10, nên truy hồi vẫn tắt. Hai nguyên nhân thấy được:

- Từ phổ biến trong câu hỏi đời thường cũng khớp, và chưa có ngưỡng điểm nên gần như câu nào cũng có bài trả về.
- Mục `commands` viết lệch chủ đề: đáng ra nói về lệnh chạy test, thư mục và suite, nhưng lại nói về lệnh ghi của API. Một trong bốn câu trượt là do lỗi này của corpus.
