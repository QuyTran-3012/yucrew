### I/O trong route
```json library-rule
{"id":"fastapi-route-io","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"PYF-R01","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://fastapi.tiangolo.com/async/","accessed":"2026-12-27","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["fastapi-check-blocking-io"]}
```
Sai: SDK chặn trong route async: `async def get(): return sdk.read()`
Đúng: Route đồng bộ: `def get(): return sdk.read()`
Kiểm: Test đồng thời; review SDK.
Không áp dụng khi: SDK có API async: dùng `await`.

### Lỗi dependency yield
```json library-rule
{"id":"fastapi-yield-error","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"PYF-R02","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://fastapi.tiangolo.com/tutorial/dependencies/dependencies-with-yield/","accessed":"2026-12-27","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `try: yield resource
except ValueError: pass`
Đúng: `try: yield resource
finally: await resource.aclose()`
Kiểm: Test lỗi và cleanup.
Không áp dụng khi: Dịch lỗi bằng `raise ... from exc`.

### Transaction trước phản hồi
```json library-rule
{"id":"fastapi-transaction","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":["S"],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"PYF-R03","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://fastapi.tiangolo.com/advanced/advanced-dependencies/","accessed":"2026-12-27","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Commit sau `yield` request-scope: response đã gửi trước khi commit chạy, nên commit lỗi vẫn bị xem là thành công.
Đúng: Service sở hữu transaction: `await service.save_and_commit(); return result`
Kiểm: Test lỗi commit không trả 2xx.
Không áp dụng khi: Đọc thuần không commit.

### Schema đầu ra
```json library-rule
{"id":"fastapi-public-output","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"PYF-R07","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://fastapi.tiangolo.com/tutorial/response-model/","accessed":"2026-12-27","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `return {"id": 1, "secret": secret}`
Đúng: `@app.get("/me", response_model=UserOut)`; `UserOut` chỉ gồm id.
Kiểm: Test key lỗi và Response.
Không áp dụng khi: Streaming tự serialize theo hợp đồng an toàn.

### Schema PATCH
```json library-rule
{"id":"fastapi-input-schema","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"PYF-R08","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.pydantic.dev/latest/concepts/fields/","accessed":"2026-12-27","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: PATCH `class Patch(BaseModel): note: str | None` bắt buộc có `note` dù client được phép bỏ.
Đúng: `class Patch(BaseModel): note: str | None = None`; dùng `patch.model_dump(exclude_unset=True)` để phân biệt bỏ trường với null; đặt `model_config = ConfigDict(extra="forbid")` để từ chối trường lạ.
Kiểm: Test thiếu, null, sai kiểu, thừa.
Không áp dụng khi: Metadata mở có chủ đích.

### Lỗi validator
```json library-rule
{"id":"fastapi-validator","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"PYF-R09","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.pydantic.dev/latest/migration/#typeerror-is-no-longer-converted-to-validationerror-in-validators","accessed":"2026-12-27","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `if not value: raise TypeError("empty")`
Đúng: `if not value: raise ValueError("empty")`
Kiểm: Test rỗng trả 422.
Không áp dụng khi: TypeError là lỗi lập trình.

### Vòng đời tài nguyên
```json library-rule
{"id":"fastapi-lifespan","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"PYF-R10","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://fastapi.tiangolo.com/reference/fastapi/","accessed":"2026-12-27","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Mỗi request bỏ client: `client = AsyncClient()`
Đúng: Trong lifespan: `async with AsyncClient() as client: yield {"client": client}`; pool cũng đóng khi shutdown.
Kiểm: Test startup, shutdown, đóng tài nguyên.
Không áp dụng khi: Client ngắn hạn có context.

### Việc nền bền vững
```json library-rule
{"id":"fastapi-background","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"PYF-R11","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://www.starlette.io/background/","accessed":"2026-12-27","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Việc bền: `background.add_task(deliver, item)`
Đúng: `await durable_queue.enqueue(item)` trước response; queue phải bền.
Kiểm: Test kill process, phục hồi việc.
Không áp dụng khi: Best effort được phép mất.

### Quyền trên đối tượng
```json library-rule
{"id":"fastapi-object-access","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"PYF-R14","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://fastapi.tiangolo.com/advanced/security/oauth2-scopes/","accessed":"2026-12-27","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `return await repo.get(item_id)` sau xác thực.
Đúng: `item = await repo.get_owned(item_id, principal.subject)`; không có quyền trả 404.
Kiểm: Test hai chủ, ngoài nhận 404.
Không áp dụng khi: Đối tượng công khai.

### Cấu hình khởi động
```json library-rule
{"id":"fastapi-configuration","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"PYF-R15","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.pydantic.dev/latest/concepts/pydantic_settings/","accessed":"2026-12-27","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `url = os.getenv("APP_URL", "production-default")`
Đúng: `url = os.environ["APP_URL"]` khi startup; thiếu thì dừng.
Kiểm: Test thiếu cấu hình offline.
Không áp dụng khi: Default vô hại.

### Test vòng đời
```json library-rule
{"id":"fastapi-test-lifespan","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"PYF-R16","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://fastapi.tiangolo.com/advanced/async-tests/","accessed":"2026-12-27","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `transport = ASGITransport(app=app)`; không phục hồi override.
Đúng: `with TestClient(app) as client: ...` chạy lifespan; phục hồi `dependency_overrides` trong `finally`.
Kiểm: Test startup, shutdown, override.
Không áp dụng khi: App không có lifespan; vẫn phục hồi override.

### Deadline và pool
```json library-rule
{"id":"fastapi-deadline","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"PYF-R18","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://www.python-httpx.org/advanced/timeouts/","accessed":"2026-12-27","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["fastapi-check-client-timeout"]}
```
Sai: `AsyncClient(timeout=None)`
Đúng: `AsyncClient(timeout=httpx.Timeout(5), limits=httpx.Limits(max_connections=20))`
Kiểm: Test upstream treo, pool cạn.
Không áp dụng khi: Stream có deadline và idle riêng.

### Idempotency
```json library-rule
{"id":"fastapi-idempotency","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"PYF-R13","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `await post(payload); await post(payload)` sau timeout.
Đúng: `await post(payload, idempotency_key=stable_key)`; server lưu kết quả, từ chối key khác payload.
Kiểm: Test mất response, replay một hiệu ứng.
Không áp dụng khi: Đọc thuần.

### Thiết kế SOLID
```json library-rule
{"id":"fastapi-solid","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S","O","L","I","D"],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"SOLID","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://fastapi.tiangolo.com/tutorial/bigger-applications/","accessed":"2026-12-27","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Router tự xử lý: `return await database.save(data)`
Đúng: S: router gọi `service.save(data)`; O/D: `Depends(get_store)` tiêm port; I: port chỉ có `save`; L: fake giữ lỗi và quyền như store thật.
Kiểm: Review; contract test fake và store.
Không áp dụng khi: Handler nhỏ.
