### Export token
```json library-rule
{"id":"nestjs-module-export","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/03-nestjs-architecture.md","url":null,"accessed":null,"anchor":null,"source_digest":"0a60b0f0360990d5498487378f17829d22bb9e4c587063be7211adbca7f28955","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Import module nhưng token chỉ nằm trong providers.
Đúng: Module sở hữu export token; consumer import module đó.
Kiểm: test
Không áp dụng khi: Provider chỉ dùng nội bộ module.

### Alias cùng instance
```json library-rule
{"id":"nestjs-shared-instance","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/03-nestjs-architecture.md","url":null,"accessed":null,"anchor":null,"source_digest":"0a60b0f0360990d5498487378f17829d22bb9e4c587063be7211adbca7f28955","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Hai token cache cùng dùng useClass.
Đúng: Đăng ký cache một lần; token thứ hai dùng useExisting.
Kiểm: test
Không áp dụng khi: Hai cache phải độc lập theo hợp đồng.

### Context cho job
```json library-rule
{"id":"nestjs-job-context","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/03-nestjs-architecture.md","url":null,"accessed":null,"anchor":null,"source_digest":"0a60b0f0360990d5498487378f17829d22bb9e4c587063be7211adbca7f28955","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Resolve request provider trong job với context rỗng.
Đúng: Gắn payload bằng registerRequestByContextId trước resolve.
Kiểm: test
Không áp dụng khi: Provider không đọc REQUEST.

### Vòng module
```json library-rule
{"id":"nestjs-module-cycles","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/03-nestjs-architecture.md","url":null,"accessed":null,"anchor":null,"source_digest":"0a60b0f0360990d5498487378f17829d22bb9e4c587063be7211adbca7f28955","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Hai module import nhau vì service gọi chéo.
Đúng: Tách phần chung sang module thứ ba; import một chiều.
Kiểm: test
Không áp dụng khi: Phụ thuộc hai chiều thật sự không thể tách; xử lý forwardRef ở cả hai phía.

### Lan scope
```json library-rule
{"id":"nestjs-request-scope","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/03-nestjs-architecture.md","url":null,"accessed":null,"anchor":null,"source_digest":"0a60b0f0360990d5498487378f17829d22bb9e4c587063be7211adbca7f28955","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Cho service dùng chung phụ thuộc request-scoped provider.
Đúng: Giữ dữ liệu request ở biên, truyền giá trị cần thiết vào service.
Kiểm: review
Không áp dụng khi: Service thực sự cần trạng thái riêng mỗi request.

### Controller
```json library-rule
{"id":"nestjs-controller-boundary","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S"],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/03-nestjs-architecture.md","url":null,"accessed":null,"anchor":null,"source_digest":"0a60b0f0360990d5498487378f17829d22bb9e4c587063be7211adbca7f28955","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Controller viết SQL và quyết định nghiệp vụ.
Đúng: Controller nhận request, gọi use case và trả response.
Kiểm: review
Không áp dụng khi: Route đơn giản chỉ trả giá trị tĩnh; không cần service riêng.

### Biến thể provider
```json library-rule
{"id":"nestjs-provider-extension","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["O","D"],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/03-nestjs-architecture.md","url":null,"accessed":null,"anchor":null,"source_digest":"0a60b0f0360990d5498487378f17829d22bb9e4c587063be7211adbca7f28955","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Service tự chọn class gửi thông báo bằng nhiều nhánh.
Đúng: Khi có nhiều cách gửi thật, inject token cho hợp đồng gửi.
Kiểm: review
Không áp dụng khi: Chỉ có một cách gửi, gọi provider trực tiếp.

### Hợp đồng thay thế
```json library-rule
{"id":"nestjs-provider-contract","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["L"],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/03-nestjs-architecture.md","url":null,"accessed":null,"anchor":null,"source_digest":"0a60b0f0360990d5498487378f17829d22bb9e4c587063be7211adbca7f28955","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Provider thay thế cache trả dữ liệu của tenant khác.
Đúng: Mọi binding của token giữ hợp đồng cách ly tenant và lỗi.
Kiểm: test
Không áp dụng khi: Token không có binding thay thế.

### Token hẹp
```json library-rule
{"id":"nestjs-narrow-provider","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["I"],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/03-nestjs-architecture.md","url":null,"accessed":null,"anchor":null,"source_digest":"0a60b0f0360990d5498487378f17829d22bb9e4c587063be7211adbca7f28955","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Controller chỉ đọc nhưng inject cổng quản trị có cả ghi.
Đúng: Cấp token chỉ có thao tác đọc cho consumer đó.
Kiểm: review
Không áp dụng khi: Consumer thực sự cần cả đọc và ghi.

### DTO runtime
```json library-rule
{"id":"nestjs-dto-validation","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/06-dto-validation-logging.md","url":null,"accessed":null,"anchor":null,"source_digest":"5c844865b32992c585be80814fef21872addaf7c83f753b880fdc668805d23e0","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: @Body dùng interface và tin kiểu TypeScript.
Đúng: Dùng DTO class, decorator và ValidationPipe; kiểm cả trường lồng.
Kiểm: test
Không áp dụng khi: Route không nhận dữ liệu ngoài.

### Kiểu trong guard
```json library-rule
{"id":"nestjs-guard-types","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/04-nestjs-request-lifecycle.md","url":null,"accessed":null,"anchor":null,"source_digest":"1087b006cfa09f3fa71368f900346fd11610824e34938744b13d6cca7ab2b408","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":["nestjs-check-guard-types"]}
```
Sai: Guard so số userId với chuỗi param bằng ===.
Đúng: Parse và kiểm param trước khi so cùng kiểu với userId.
Kiểm: tsc và test
Không áp dụng khi: Không so định danh từ route.

### Filter lỗi
```json library-rule
{"id":"nestjs-filter-errors","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/06-dto-validation-logging.md","url":null,"accessed":null,"anchor":null,"source_digest":"5c844865b32992c585be80814fef21872addaf7c83f753b880fdc668805d23e0","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Filter trả exception.message bất ngờ cho client.
Đúng: Trả lỗi chung; giữ status và header của lỗi HTTP đã biết.
Kiểm: test
Không áp dụng khi: Không có custom filter.

### Dừng ứng dụng
```json library-rule
{"id":"nestjs-shutdown","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/03-nestjs-architecture.md","url":null,"accessed":null,"anchor":null,"source_digest":"0a60b0f0360990d5498487378f17829d22bb9e4c587063be7211adbca7f28955","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Provider giữ kết nối nhưng không đóng khi Nest dừng.
Đúng: Bật enableShutdownHooks cho tín hiệu và đóng tài nguyên trong lifecycle hook.
Kiểm: test
Không áp dụng khi: Ứng dụng không sở hữu tài nguyên cần đóng.

### Test module thật
```json library-rule
{"id":"nestjs-real-module-test","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"owner-notes","path":"lessons/04-backend/03-nestjs-architecture.md","url":null,"accessed":null,"anchor":null,"source_digest":"0a60b0f0360990d5498487378f17829d22bb9e4c587063be7211adbca7f28955","author":"Chủ sở hữu","license":"Sử dụng nội bộ","attribution":"Diễn đạt lại từ tài liệu của chủ sở hữu","scope":"Sử dụng nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Test consumer bằng mock cả provider và wiring.
Đúng: Compile TestingModule với module thật; kiểm resolve và hành vi provider.
Kiểm: test
Không áp dụng khi: Không có module hay provider liên quan trong thay đổi.

