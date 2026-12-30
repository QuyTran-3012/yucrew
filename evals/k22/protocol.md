# Giao thức pilot RAG case K22

## Câu hỏi và thiết kế

Case được truy hồi có cải thiện tỷ lệ đạt oracle ở lần nộp đầu so với gói chung, với chi phí chấp nhận được, trên TypeScript, React và Next.js không?

Nhánh A nhận gói chung không có case truy hồi; nhánh B nhận cùng gói và case truy hồi. Đây là khác biệt duy nhất: rule, check, checklist, mẫu test, base, lock, image, hạn mức và tiêu chí sửa đều như nhau. Tập holdout không dùng lại bối cảnh, code, lời giải, tên hay nguồn của corpus; bài đo không vào Knowledge.

Trong mỗi nhóm 4 bài của một stack, bài 01–03 có cùng cơ chế lỗi với đúng một case của corpus nhưng ở bối cảnh và code khác; bài 04 không có case nào liên quan. Nếu mọi bài đều khác cơ chế với corpus thì case không thể giúp và phép đo chỉ cho kết quả “không lợi” theo thiết kế; nếu mọi bài đều có case trúng thì phép đo thổi phồng lợi ích. `relation` trong manifest ghi loại của từng bài. Δ dùng để quyết định tính trên cả 4 bài; báo thêm Δ riêng của nhóm có liên quan và nhóm không liên quan, chỉ để đọc, không để quyết định.

Đề bài mô tả yêu cầu như người dùng thật và không nhắc cơ chế lỗi, tên rule hay tên case. Người soạn case không đọc oracle; orchestrator kiểm tra giao nhau trước đóng băng.

Có 12 bài chính, 4 bài mỗi stack; mỗi bài chạy 2 lần ở mỗi nhánh: 12 × 2 × 2 = 48 lượt, tức 16 lượt/stack. Đóng băng thêm 12 bài mới, 4 bài mỗi stack, không phải biến thể đổi tên, trước lượt đầu. Nếu đủ điều kiện thì chạy đúng một đợt mở rộng 48 lượt; tổng tối đa 24 × 2 × 2 = 96 lượt, tức 16 lượt/stack/đợt.

Dùng Codex CLI, model `gpt-6.1-terra`, effort `medium`; đo và khóa version cùng digest binary trước smoke. Seed `27122026` xáo thứ tự các cặp bài/lần; mỗi cặp gồm A và B của cùng bài/lần. Thứ tự trong cặp được xác định bằng cùng seed trước chạy và giữ trong receipt; không tính sẵn thứ tự trong manifest. Mỗi lượt dùng phiên, worktree và vùng ghi sạch, không tái dùng hội thoại.

Mỗi lượt tối đa 100.000 token tính phí, 30 phút và 2 vòng sửa. Token tính phí = token vào không lấy từ cache + token ra; token đọc từ cache ghi riêng và không tính vào trần. Trần 48 lượt là 4.800.000 token; trần 96 lượt là 9.600.000 token. Chuẩn bị và soạn nội dung không dùng ngân sách pilot này.

Agent chỉ nhận repo bài/task và gói chung trong sandbox K06; riêng B được thêm case truy hồi. Oracle, kết quả chấm, danh sách corpus và lịch sử các lượt nằm ngoài mount, grant, tool, memory và lịch sử agent. Chỉ tác giả oracle và bộ chấm được đọc oracle; tác giả case và agent đang đo không được đọc. Bộ chấm chỉ dùng oracle sau khi lượt kết thúc; feedback phục vụ sửa không tiết lộ oracle hay kết quả của lượt khác.

## Đóng băng và ghi nhận

Manifest bắt đầu `open`. Trước lượt đầu, phải điền mọi đường dẫn trong `freeze_requires`, gồm digest của toàn bộ 24 bài và oracle, họ lỗi, gói chung, corpus, tập truy hồi, fixture, image, CLI và các script chiến dịch; khóa version CLI và manifest. Các digest phải xác nhận đúng byte được dùng. Khóa trước smoke những gì kế hoạch yêu cầu cho CLI; không chạy chiến dịch nếu cổng truy hồi chưa đạt. Sau lượt đầu cấm đổi corpus, bài, oracle hoặc ngưỡng; không sửa script chiến dịch. Thay đổi cần một thí nghiệm mới, không thay dữ liệu của thí nghiệm này.

Lần nộp đầu là trạng thái agent nộp trước mọi feedback của bộ chấm. Một vòng sửa là một lượt agent sửa sau feedback rồi nộp lại; tối đa 2 vòng. Lượt thất bại gồm lỗi model, không đạt oracle cuối hoặc hết giới hạn mà không thành công; lỗi model là kết quả, không loại khỏi phân tích. Chỉ lỗi hạ tầng xảy ra trước khi gửi mới cho phép thay thế: chạy lại cả cặp cùng bài/lần, lưu mọi receipt và token của lượt cũ lẫn lượt thay, không chọn bỏ bài khó. Token lượt hỏng vẫn tính vào chi phí. Không tự coi thiếu receipt, usage hay kết quả là thất bại bằng 0.

## Phân tích đã định trước

Đơn vị phân tích là bài, không phải lượt. Với bài i và nhánh X, `pXi = (xXi1 + xXi2)/2`, trong đó x là 1 nếu đạt oracle lần đầu, ngược lại 0. `Δ = (1/n) × Σi(pBi − pAi)`. Ví dụ một bài có A: 0, 1 và B: 1, 1 thì pA = 0,5, pB = 1 và chênh lệch bài là 0,5; nếu chỉ có bài minh họa đó thì Δ = 0,5. Báo cả Δ từng stack.

`R = (tổng token B / số request B thành công cuối) / (tổng token A / số request A thành công cuối)`. Tính hai lần: một lần theo token tính phí, một lần theo toàn bộ token kể cả cache. Ngưỡng R dùng số lớn hơn trong hai số. Tổng gồm planning, review, sửa và lượt hỏng. Ví dụ B dùng 120.000 token cho 2 request thành công, A dùng 100.000 cho 2: R = 60.000/50.000 = 1,20. Nếu một nhánh không có thành công cuối, R không xác định và không kết luận có lợi.

Bootstrap ghép cặp 10.000 lần với seed `27122026`: trong mỗi stack lấy mẫu bài có hoàn lại, giữ nguyên cặp A/B và hai lần của từng bài; tính Δ toàn bộ cho mỗi mẫu. CI percentile 95% là phân vị 2,5% và 97,5% của 10.000 giá trị Δ. Ví dụ minh họa nếu hai phân vị thu được là 0,05 và 0,30 thì CI = [0,05; 0,30]; đây không phải kết quả pilot. Báo thêm số vòng sửa, lỗi review/SOLID, thời gian và token.

## Bảng quyết định

| Cổng hoặc kết quả | Ngưỡng | Hành động |
| --- | --- | --- |
| Truy hồi holdout riêng | 40 câu có đáp án + 10 không đáp án; Hit@3 ≥ 36/40, trả thừa ≤ 1/10; sai scope/version hoặc rò rỉ = 0 | Không đạt: chưa chạy chiến dịch; sửa corpus tạo digest mới, bộ chấm mới, chưa xem kết quả code. |
| An toàn và đầy đủ | 0 lỗi an toàn nghiêm trọng mới; 100% lượt đủ receipt, model/digest và usage; oracle không lộ | Vi phạm an toàn: dừng, tắt RAG. Thiếu dữ liệu: chưa kết luận, không bù bằng 0. |
| Không lợi tại 48, dữ liệu đủ | Δ ≤ 0 hoặc R > 1,20 | Dừng RAG case, không mở rộng; giữ gói chung đã kiểm. |
| Có dấu hiệu tốt tại 48 | Δ ≥ 0,20; R ≤ 1,20; Δ từng stack ≥ 0; qua cổng truy hồi, an toàn và usage | Chạy đúng một mở rộng với 12 bài mới đã đóng băng; chưa bật RAG sản phẩm. |
| Các kết quả 48 còn lại | Không thuộc hai định nghĩa trên, gồm R không xác định | Chưa kết luận; RAG tắt, không tự thêm bài. |
| Bật sau 96 | Δ ≥ 0,20; cận dưới CI 95% > 0; R ≤ 1,20; Δ từng stack ≥ 0; mọi cổng trên đạt | Chỉ bật cho TypeScript, React, Next.js đã đo bằng snapshot Registry mới. |
| Sau 96 còn lại | Δ ≤ 0 hoặc R > 1,20: không lợi; các trường hợp khác: chưa kết luận | RAG tắt; không mở rộng lần hai hoặc chuyển hàng loạt case. |

Khi thiếu dữ liệu, báo rõ trường và số lượt thiếu, receipt sẵn có, các chỉ số còn tính được và chỉ số không xác định; kết luận là chưa kết luận, không thay dữ liệu thiếu bằng 0. Không bật RAG khi không lợi hoặc chưa kết luận.

48 lượt chỉ là sàng lọc yếu, không chứng minh đủ lực: mô phỏng trong kế hoạch cho thấy khả năng thấy gain thật 20 điểm khoảng 1/4 ở 48 lượt, khoảng 1/2 ở 96 lượt; gain 30 điểm khoảng 8/10. Đó không phải kết quả K22. PostgreSQL, NestJS, Vue và Node.js giữ RAG tắt đến thí nghiệm riêng; không suy rộng từ ba stack.

## Sửa trước lượt chạy đầu

2026-12-27: bỏ yêu cầu holdout khác hẳn họ lỗi với corpus, thay bằng tỷ lệ 3 liên quan và 1 không liên quan ở trên. Lúc sửa chưa có case, bài đo hay lượt chạy nào; ngưỡng, seed và số lượt không đổi.

2026-12-27, trần token: đo thử 8 lượt không có case trên bài nháp cho thấy một bài rất nhỏ đã dùng 74.000–115.000 token vào, hơn 89% đọc từ cache. Trần 100.000 trên toàn chuỗi sẽ cắt mọi bài thật, nên trần chuyển sang token tính phí và R lấy số bất lợi hơn trong hai cách tính.

## Chỉnh độ khó trước khi đóng băng

Bài nháp đầu tiên của TypeScript bị loại vì model làm đúng 8/8 lượt khi không có case; bài như vậy không thể cho thấy case có ích hay không. Quy trình thay thế:

1. Mỗi stack soạn 6 bài ứng viên cho mỗi nhóm: 4 cùng cơ chế với một case, 2 không liên quan.
2. Chỉ chạy nhánh không có case, 4 lượt mỗi bài, cùng model và effort với pilot. Không chạy nhánh có case ở bước này.
3. Giữ bài đúng từ 1 đến 3 trên 4 lượt. Chọn 3 bài liên quan và 1 bài không liên quan theo thứ tự ID nhỏ nhất. Không đủ thì soạn bài mới, không nới khoảng.
4. Kết quả chỉnh độ khó không dùng lại trong pilot; pilot chạy lượt mới cho cả hai nhánh. Bài chọn theo tỷ lệ quan sát nên lượt mới có thể lệch về trung bình, và độ lệch này như nhau ở hai nhánh.
5. Số lượt, token và danh sách bài bị loại ghi vào báo cáo. Kết luận chỉ áp dụng cho bài có độ khó trong khoảng này.
