# Thiết kế hệ thống trước khi lập kế hoạch

K32 thêm bước thiết kế hệ thống và bước rà thiết kế cho yêu cầu thay đổi repository. Thiết kế hệ thống nói về công nghệ, các phần của hệ thống, dữ liệu và API. Bạn xem và duyệt cùng kế hoạch; đây là phần khác với bản mẫu giao diện và cửa duyệt giao diện.

## Mức thiết kế được chọn thế nào?

Với các luồng tính năng, tính năng giao diện và refactor, bước tiếp nhận (`intake`) ghi bốn dữ kiện: có đổi dữ liệu, có đổi API, có phải thay đổi lớn và lý do. Mã của YuCrew dùng các dữ kiện này cùng lựa chọn của bạn để quyết định mức thiết kế. Thiếu hoặc sai dữ kiện thì đầu ra bị trả về, không tự đoán.

Với repository đã có mã:

| Lựa chọn hoặc dữ kiện | Kết quả |
| --- | --- |
| Tự động, không đổi dữ liệu, API và không phải thay đổi lớn | Bỏ qua thiết kế (`none`) |
| Tự động, có ít nhất một trong ba thay đổi trên | Thiết kế phần thay đổi (`delta`) |
| Luôn thiết kế | Thiết kế phần thay đổi (`delta`) |
| Bỏ qua | Bỏ qua thiết kế (`none`) |

Mức toàn hệ thống (`full`) dùng khi commit gốc chưa có mã. Chỉ README hoặc các file cấu hình được bộ nhận diện loại trừ không được tính là có mã. Mức thiết kế được lưu cùng kết quả tiếp nhận, nên khởi động lại không làm mất quyết định. Luồng sửa lỗi và việc nhỏ không có hai bước thiết kế mới. Tài liệu này chỉ hướng dẫn thay đổi repository đã có mã.

## Đọc thiết kế và bản rà

Bước **Thiết kế hệ thống** (`system_design`) ghi stack và phiên bản, lý do chọn hoặc đổi stack, thành phần và kết nối, bảng dữ liệu hoặc collection, API và quyền, bố cục thư mục, quyết định và giả định. YuCrew kiểm tra các tham chiếu, đường dẫn, API trùng và giới hạn kích thước; việc nội dung có hợp lý hay không vẫn cần được rà và được bạn xem.

Bước **Rà thiết kế hệ thống** (`system_design_review`) chạy với mức `full`, hoặc `delta` có cờ thay đổi lớn. Bước này chỉ đọc. YuCrew ưu tiên CLI khác với CLI đã tạo đúng bản thiết kế đang xem. Nếu bạn phân công riêng cho bước rà thì theo phân công đó; nếu chỉ có một loại CLI phù hợp thì dùng phiên mới cùng loại. Trang duyệt ghi rõ khi cùng loại AI thiết kế và rà. CLI khác đang chờ quota thì chờ theo cơ chế quota.

Mỗi điểm rà có mức cần sửa (`must_fix`) hoặc cân nhắc (`consider`), mục liên quan, lý do và đề xuất. Có điểm cần sửa thì thiết kế được sửa một lượt và rà lại; lượt này có bộ đếm riêng với lượt sửa code. Điểm còn mở sau đó được đưa cho bạn quyết. Rà không hoàn tất sau các lần thử thì ghi **chưa được rà**. Bản rà không thay quyết định duyệt của bạn.

## Duyệt hoặc trả về

Ở cửa duyệt kế hoạch, xem thiết kế, giả định, điểm rà rồi kế hoạch. Khi trả về, chọn một trong hai hướng:

- **Sửa thiết kế**: chạy lại từ thiết kế, qua bước rà nếu đủ điều kiện, rồi lập lại kế hoạch.
- **Chỉ sửa kế hoạch**: giữ thiết kế, lập lại kế hoạch theo ý kiến của bạn.

Lựa chọn được ghi vào nhật ký. Bản duyệt gắn với đúng thiết kế, bản rà và kế hoạch; một phần đổi thì cần duyệt lại. YuCrew kiểm lại trước khi cho task chạy. Task có liên quan tới dữ liệu hoặc API phải trỏ tới mục thiết kế; mục chưa được làm phải có lý do. Quyết định thiết kế phải được đúng một task ghi thành file, nằm trong vùng task được sửa và đi qua kiểm tra cùng pull request. Nếu repo đã có thư mục quyết định thì dùng thư mục đó, nếu chưa có thì dùng `docs/architecture/`.

## Stack ngoài Library

YuCrew so tên công nghệ và phiên bản với bản Library mà yêu cầu đã ghim. Phiên bản nằm ngoài khoảng hỗ trợ cũng tính là ngoài Library. Bạn cần chọn ở cửa duyệt:

| Lựa chọn | Điều xảy ra |
| --- | --- |
| **Làm luôn, bổ sung sau** | Chạy tiếp; ghi vào danh sách gói ngoài Library, để bước review biết phần chưa có luật. |
| **Đổi sang stack có sẵn** | Ghi stack bạn muốn dùng, quay lại thiết kế. |
| **Bổ sung Library trước** | Dừng yêu cầu và ghi lý do. Khi có Library mới, dùng **Tạo lại với Library mới** rồi thiết kế và duyệt lại. |

Chưa chọn thì không duyệt chạy tiếp được; kế hoạch đổi thì phải chọn lại. Bản cài chưa cho nhập nội dung Library khóa lựa chọn bổ sung trước và nút tạo lại, kèm lý do. Không tự chuyển yêu cầu đang chờ sang Library mới.

## Sơ đồ trên trang thiết kế

Trang thiết kế có sơ đồ kiến trúc và sơ đồ dữ liệu khi có dữ liệu tương ứng và bộ vẽ sẵn sàng. Sơ đồ dùng `archify` từ dữ liệu thiết kế đã lưu, không nhờ model vẽ lại. Hộp vẽ không có mạng, khóa hay repo được gắn vào; có giới hạn CPU, RAM, thời gian và dung lượng. Trình duyệt mở kết quả trong khung cách ly, không cho chạy script hay kết nối ra ngoài. Thiếu image, hết giờ, quá dung lượng hoặc đang bận thì trang báo lý do; danh sách và bảng thiết kế vẫn dùng để duyệt được.

**Cấu hình trên bản cài:** `./yucrew install` và `update` dựng image từ `deploy/runtime/diagram.Dockerfile`, ghim digest cục bộ vào `YUCREW_DIAGRAM_IMAGE` trong `compose-vars` và truyền cùng giá trị cho worker và API. Cách cung cấp giống image bản đồ mã: dựng thất bại thì giữ digest image cũ nếu còn trên máy; chưa có thì ghi `unavailable`. Rollback giữ digest cũ. Khóa `YUCREW_DIAGRAM_IMAGE` cũng được bộ kiểm cấu hình worker chấp nhận. Khi vận hành các tiến trình riêng, đặt cùng image cho worker và API; không đặt, đặt rỗng hoặc `unavailable` đều có nghĩa chưa có bộ vẽ.

Worker dùng quyền Docker đã có để quét artifact thiết kế bằng keyset, kiểm bytes với digest artifact rồi vẽ cả tiếng Anh và tiếng Việt ngoài giao dịch database, trên luồng nền riêng với bước chạy yêu cầu. Không kéo image lúc vẽ. Hộp giữ nguyên mạng `none`, filesystem chỉ đọc, bỏ mọi capability, `no-new-privileges`, user `10001:10001`, RAM 128 MiB, CPU 0,5, tối đa 32 PID, tmpfs 8 MiB, thời hạn 20 giây và đầu ra tối đa 2 MiB. Không gắn repo, khóa hay socket vào hộp vẽ.

Kết quả dẫn xuất nằm ở `data/diagrams/`, ghi nguyên tử và khóa theo digest nguồn/image để các worker không vẽ trùng cùng lúc. Khóa cache gồm digest artifact, image, loại sơ đồ, ngôn ngữ và phiên bản bộ ghép. API chỉ đọc kho này: vẫn kiểm quyền project, digest và kích thước artifact nguồn, các trường ràng buộc và digest HTML, rồi kiểm HTML trước khi phục vụ. API giữ data chỉ đọc, **không có Docker socket hay quyền mới**. CSP có `sandbox` và khung iframe giữ sandbox rỗng; script và kết nối ngoài vẫn bị chặn.

Chưa vẽ xong thì hiện thông báo đang bận; thiếu image, hết giờ hoặc lỗi vẽ giữ thông báo hiện có và không đổi cửa duyệt. Kết quả lỗi được lưu để không mở hộp lặp vô hạn; đổi image hoặc artifact tạo khóa mới. Kho này có thể xóa để worker dựng lại, không phải bằng chứng duyệt. Các kiểm thử dùng artifact đã lưu và image Docker cục bộ; chưa chạy install/update trên bản cài thật.

## Ghi hiện trạng repository đã có

Luồng ghi hiện trạng là yêu cầu riêng, không tự chạy vì cần token. Máy chủ chỉ cho ghi phần tài liệu còn thiếu ở `docs/architecture/current-state.md` và `docs/design-system.md`. Nếu nhận ra tài liệu tương đương ở các đường dẫn được hỗ trợ, luồng giữ nguyên và dẫn tới tài liệu đó; không suy rằng mọi tên tài liệu tùy ý đều được nhận ra.

Kế hoạch của AI không nới được vùng ghi. Thay đổi ngoài vùng, xóa, đổi tên hoặc dùng symlink bị chặn. Nhận định cần dẫn file và dòng ở commit gốc; mã kiểm vị trí dẫn chứng có thật, còn nội dung đúng hay không cần review và bạn xem. Khi code làm cùng việc theo nhiều cách, tài liệu liệt kê nơi làm và đề xuất một cách, không tự sửa code cũ. Sau khi gộp pull request, hai đường dẫn tài liệu mặc định trên được đọc vào ngữ cảnh các yêu cầu sau như quy tắc của repo.

## Skill, thứ tự và giới hạn

Xem [Phân công và skill](agents.md): mỗi stage nhận tối đa **10 skill**, tính cả skill phụ thuộc. Skill có thứ tự số nhỏ được xét trước; cùng thứ tự thì theo tên, chưa có thứ tự thì đứng cuối. Skill trong repo thay skill đi kèm vẫn giữ thứ tự của mục bị thay. Cả cụm skill và phần phụ thuộc không vừa thì bỏ phần thêm của cả cụm, ghi `over_limit` trong kết quả chọn skill ở trang chạy; không chặn stage chỉ vì vượt trần. Trang thêm skill cảnh báo trước.

Skill được chọn theo stage, stack, vùng file và dữ kiện đã biết. Không biết dữ kiện khác với biết là không có; không chọn skill có điều kiện khi chưa biết và ghi lý do. Các skill cho bước thiết kế và rà đã được gắn trong cấu hình hiện tại. [Bảng dung lượng skill thiết kế](design-skill-sizes.md) là phép ước lượng ngoại tuyến; [hướng dẫn đo nhóm skill](skill-measurement.md) giải thích cách so sánh.

Tài liệu này được đối chiếu với mã nguồn. Chưa kiểm với model thật chất lượng thiết kế, hiệu quả của bước rà, số token thực dùng hoặc mức giảm lỗi nhờ các skill mới; số đo dung lượng không chứng minh các kết quả đó.
