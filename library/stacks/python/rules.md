### Chặn vòng lặp
```json library-rule
{"id":"python-blocking","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":null,"path":null,"url":"https://docs.python.org/3.12/library/asyncio-dev.html","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.astral.sh/ruff/rules/blocking-sleep-in-async-function/","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["python-check-async-blocking"]}
```
Sai: `async def f(): time.sleep(1)`
Đúng: `async def f(): await asyncio.sleep(1)`
Kiểm: Ruff ASYNC251
Không áp dụng khi: ngoài event loop.

### Sở hữu task và hạn
```json library-rule
{"id":"python-tasks","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":null,"path":null,"url":"https://docs.python.org/3.12/library/asyncio-task.html","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.astral.sh/ruff/rules/asyncio-dangling-task/","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["python-check-dangling-task"]}
```
Sai: `asyncio.create_task(work())`
Đúng: Giữ task trong `TaskGroup`, chờ hoàn tất và đặt hạn bằng `asyncio.timeout`.
Kiểm: Ruff RUF006; test.
Không áp dụng khi: đã có chủ và hạn.

### Truyền hủy
```json library-rule
{"id":"python-cancellation","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":null,"path":null,"url":"https://docs.python.org/3.12/library/asyncio-task.html","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.astral.sh/ruff/rules/catch-exception-or-base-exception/","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `except BaseException: return None`
Đúng: `finally: await release()`
Kiểm: Ruff BLE001; test.
Không áp dụng khi: dọn rồi ném lại.

### Bắt đúng lỗi
```json library-rule
{"id":"python-exceptions","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":null,"path":null,"url":"https://docs.python.org/3.12/library/exceptions.html","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.astral.sh/ruff/rules/catch-exception-or-base-exception/","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.python.org/3.12/reference/simple_stmts.html#the-raise-statement","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `except Exception: return []` che lỗi.
Đúng: `except ValueError as exc: raise InvalidInput(...) from exc`.
Kiểm: Ruff BLE001; test.
Không áp dụng khi: biên ghi lỗi rồi ném lại.

### Giá trị mặc định
```json library-rule
{"id":"python-defaults","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":null,"path":null,"url":"https://docs.python.org/3.12/faq/programming.html","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.astral.sh/ruff/rules/mutable-parameter-default/","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["python-check-mutable-default"]}
```
Sai: `def add(x, items=[]): items.append(x)`
Đúng: `def add(x, items=None):
    items = [] if items is None else items
    items.append(x)`
Kiểm: Ruff B006
Không áp dụng khi: cố ý chia sẻ trạng thái.

### Đóng file khi lỗi
```json library-rule
{"id":"python-cleanup","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":null,"path":null,"url":"https://docs.python.org/3.12/library/contextlib.html","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.astral.sh/ruff/rules/open-file-without-context-manager/","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `f = open(path); process(f); f.close()`
Đúng: `with open(path, encoding="utf-8") as f: process(f)`
Kiểm: Ruff SIM115
Không áp dụng khi: caller sở hữu file.

### Giờ có múi
```json library-rule
{"id":"python-datetime","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":null,"path":null,"url":"https://docs.python.org/3.12/library/datetime.html","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.astral.sh/ruff/rules/call-datetime-now-without-tzinfo/","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `datetime.now()`
Đúng: `datetime.now(UTC)`
Kiểm: Ruff DTZ005
Không áp dụng khi: cố ý lưu giờ địa phương không múi.

### Biên text và bytes
```json library-rule
{"id":"python-encoding","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":null,"path":null,"url":"https://docs.python.org/3.12/library/functions.html","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `open(path)` dùng encoding mặc định.
Sai: `data.decode("utf-8", errors="ignore")` mất dữ liệu.
Đúng: `open(path, encoding="utf-8")`; decode strict.
Kiểm: review
Không áp dụng khi: giao thức quy định encoding khác.

### Số tiền
```json library-rule
{"id":"python-money","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":null,"path":null,"url":"https://docs.python.org/3.12/library/decimal.html","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `price = 0.1 + 0.2`
Đúng: `price = Decimal("0.1") + Decimal("0.2")`
Kiểm: test
Không áp dụng khi: chấp nhận sai số float.

### Tiến trình và dữ liệu
```json library-rule
{"id":"python-process","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":null,"path":null,"url":"https://docs.python.org/3.12/library/subprocess.html","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.astral.sh/ruff/rules/subprocess-popen-with-shell-equals-true/","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["python-check-shell"]}
```
Sai: `subprocess.run("tool " + name, shell=True)`
Đúng: `subprocess.run(["tool", name], check=True)`
Kiểm: Ruff S602
Không áp dụng khi: script cố định cần shell, không nhận đầu vào ngoài.

### Giải mã dữ liệu
```json library-rule
{"id":"python-deserialize","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":null,"path":null,"url":"https://docs.python.org/3.12/library/pickle.html","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.astral.sh/ruff/rules/suspicious-pickle-usage/","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `value = pickle.loads(data)` với dữ liệu không tin cậy.
Đúng: `value = json.loads(data)` khi hợp đồng dùng JSON.
Kiểm: Ruff S301
Không áp dụng khi: nguồn pickle hoàn toàn tin cậy.

### Giữ giá trị và closure
```json library-rule
{"id":"python-values","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":null,"path":null,"url":"https://docs.python.org/3.12/faq/programming.html","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.astral.sh/ruff/rules/function-uses-loop-variable/","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":null,"path":null,"url":"https://docs.python.org/3.12/library/stdtypes.html#truth-value-testing","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["python-check-loop-closure"]}
```
Sai: `jobs = [lambda: i for i in range(3)]; n = n or 10`
Đúng: `jobs = [lambda i=i: i for i in range(3)]; n = 10 if n is None else n`
Kiểm: Ruff B023 cho closure; test giá trị.
Không áp dụng khi: cố ý đọc biến mới nhất hoặc coi rỗng là thiếu.

### Giới hạn SOLID
```json library-rule
{"id":"python-solid-scope","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["O","L"],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"SOLID","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Thêm lớp cho biến thể giả định; adapter đổi lỗi đã hứa.
Đúng: O: mở rộng khi có biến thể thật; L: giữ hợp đồng khi thay thế.
Kiểm: review
Không áp dụng khi: không dùng thay thế cùng hợp đồng.

### Oracle cho test
```json library-rule
{"id":"python-test-oracle","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":null,"path":null,"url":"https://docs.python.org/3.12/library/stdtypes.html","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `assert result`
Đúng: `assert result == {"count": 0}`
Kiểm: test
Không áp dụng khi: hợp đồng chỉ hứa truthiness.

### Quyết định riêng I/O
```json library-rule
{"id":"python-single-purpose","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S"],"sources":[{"repository":"stack-research","path":"python-fastapi.md","url":null,"accessed":null,"anchor":"SOLID","source_digest":"baa0271e12fcfd78000f360e256446199fb8336f80464647e0846dacec1f8217","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Hàm tải mạng rồi quyết định duyệt.
Đúng: Truyền dữ liệu vào hàm quyết định để test không cần mạng.
Kiểm: review
Không áp dụng khi: không có quyết định độc lập.

### Cổng nhỏ
```json library-rule
{"id":"python-narrow-port","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["I","D"],"sources":[{"repository":null,"path":null,"url":"https://docs.python.org/3.12/library/typing.html","accessed":"2026-12-28","anchor":null,"source_digest":null,"author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: Consumer nhận cả client dù chỉ gọi `get`.
Đúng: Có hai bản thật thì nhận callable hoặc Protocol một phương thức do consumer định nghĩa.
Kiểm: review
Không áp dụng khi: chưa có hai implementation.

