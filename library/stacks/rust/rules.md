### Lỗi ghi
```json library-rule
{"id":"rust-error","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R01","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["rust-check-must-use"]}
```
Sai: `let _ = std::fs::write(path, data);`
Đúng: `std::fs::write(path, data)?;`
Kiểm: rustc (sót `let _`); test.
Không áp dụng khi: hợp đồng cho phép mất telemetry.

### Dữ liệu vắng và hỏng
```json library-rule
{"id":"rust-data","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R02","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `text.parse::<u64>().ok()` làm mất lỗi.
Đúng: `let n: u64 = text.parse()?;`; `Option` riêng cho vắng.
Kiểm: test thiếu và sai dạng.
Không áp dụng khi: bộ lọc cho phép bỏ và đếm lỗi.

### Số nguyên
```json library-rule
{"id":"rust-numbers","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R03","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `let n = (a + b) as u8;`
Đúng: `let n = u8::try_from(a.checked_add(b).ok_or(Error::Overflow)?).map_err(|_| Error::Overflow)?;`
Kiểm: test biên.
Không áp dụng khi: hợp đồng cần `wrapping_add`.

### Mượn giá trị
```json library-rule
{"id":"rust-borrow","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R04","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `fn len(s: String) -> usize { s.len() }` khi caller còn dùng.
Đúng: `fn len(s: &str) -> usize { s.len() }`
Kiểm: review.
Không áp dụng khi: task cần sở hữu.

### Future có chủ
```json library-rule
{"id":"rust-future","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R06","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["rust-check-must-use"]}
```
Sai: `let _ = save();` không chạy future.
Đúng: `save().await?;`.
Kiểm: rustc (sót `let _`); test.
Không áp dụng khi: future có owner khác.

### Guard qua await
```json library-rule
{"id":"rust-lock","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R08","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `let g = state.lock()?; send(*g).await?;`
Đúng: `let x = { *state.lock()? }; send(x).await?;`
Kiểm: test xen kẽ.
Không áp dụng khi: Tokio mutex bảo vệ I/O cần giữ qua await; vẫn xét thứ tự khóa.

### Tiến độ khi hủy
```json library-rule
{"id":"rust-cancel","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R09","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: lặp `select!` với `reader.read_exact(&mut frame)` mất tiến độ khi hủy.
Đúng: `let n = reader.read(&mut frame[offset..]).await?; offset += n;` giữ offset ngoài future bị hủy.
Kiểm: test hủy sau đọc một phần.
Không áp dụng khi: shutdown cho phép bỏ frame dở.

### Kết quả task
```json library-rule
{"id":"rust-task","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R10","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `let _ = task.await?;` bỏ lỗi bên trong.
Đúng: `task.await.map_err(Error::Join)??;`.
Kiểm: test task panic và lỗi.
Không áp dụng khi: owner khác nhận handle và xử lý kết quả.

### Executor và blocking
```json library-rule
{"id":"rust-blocking","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R11","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `std::fs::read_to_string(path)?` trong handler async.
Đúng: `tokio::task::spawn_blocking(move || std::fs::read_to_string(path)).await??;` giới hạn số việc; chờ kết thúc.
Kiểm: test heartbeat.
Không áp dụng khi: trước khi runtime chạy.

### Hàng đợi và shutdown
```json library-rule
{"id":"rust-queue","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R12","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R13","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `mpsc::unbounded_channel::<Vec<u8>>()` với nguồn vô hạn.
Đúng: `let (tx, rx) = mpsc::channel(8); tx.send(item).await?;`; xử lý đóng, giới hạn byte. Dừng nhận, báo dừng, `worker.await??`.
Kiểm: test đầy, đóng và shutdown.
Không áp dụng khi: nguồn hữu hạn đã có cận byte; vẫn xử lý đóng và shutdown.

### Số byte I/O
```json library-rule
{"id":"rust-io","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R14","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `writer.write(payload)?;` bỏ số byte.
Đúng: `writer.write_all(payload)?;` hoặc dùng count và offset khi I/O một phần.
Kiểm: test writer ghi ngắn và reader đọc ngắn.
Không áp dụng khi: giao thức xử lý count.

### Panic và unsafe
```json library-rule
{"id":"rust-invariant","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R16","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R15","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `let x = unsafe { values.get_unchecked(0) };` không chứng minh cận.
Đúng: `let x = values.first();` lỗi input dùng `Result`, panic chỉ cho invariant hỏng. Nếu cần unsafe: `// SAFETY: p hợp lệ và căn chỉnh` rồi `unsafe { p.read() }`.
Kiểm: test input sai; review safety.
Không áp dụng khi: test dùng `expect` cho fixture.

### Biên HTTP và SOLID
```json library-rule
{"id":"rust-solid","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S","O","L","I","D"],"sources":[{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"SOLID","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null},{"repository":"stack-research","path":"rust.md","url":null,"accessed":null,"anchor":"RS-R18","source_digest":"c89f8a1d1fbb2447a4aaef2fade4ca0a2844b36ebd5a45cdfea7c4fd94eced40","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `service.find()` tự tạo router và store.
Đúng: `Service::new(store)`; adapter Axum gọi service, map lỗi HTTP; trait chỉ có `get`, adapter giữ `None` khác `Err`. Thêm adapter khi có biến thể thật.
Kiểm: review và test hợp đồng adapter.
Không áp dụng khi: handler nhỏ chưa cần port; không tách lớp chuyển tiếp.
