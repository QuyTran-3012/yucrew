# Bộ ca đánh giá

Mỗi ca nằm tại `cases/<id>/<version>/case.yaml`; fixture được khai trong `fixtures`. Đáp án riêng nằm tại `oracles/<id>/<version>.yaml`. Sau khi kiểm tra fixture và đáp án, đăng ký bằng `python -m aegisflow.evaluation.cases --release <id> <version>` và chạy `python -m aegisflow.evaluation.cases --check`.

Không sửa phiên bản đã đăng ký: digest trong index giữ liên kết với kết quả cũ. Khi cần thay đổi, tạo phiên bản mới và đăng ký lại.

Hợp đồng của sản phẩm hiện chưa bắt được hai lỗi: digest token đúng định dạng nhưng sai giá trị, và nguồn bài học không phải mã artifact. Vì vậy chưa có ca nào cho hai lỗi đó.

Ca holdout dành để đánh giá độc lập, không đưa mô tả, fixture hay đáp án vào prompt hoặc log.

Giới hạn khi AegisFlow làm việc trên chính repo này: prompt có danh sách đường dẫn của repo đích nên tên file trong `evals/` lộ ra, và agent đọc được file bằng công cụ đọc. Nội dung chỉ vào thẳng prompt khi `AGENTS.md` chủ động import. Vì vậy không dùng ca holdout trong repo này để đánh giá một lượt chạy trên chính repo này, và đặt tên file fixture không nói lên đáp án.
