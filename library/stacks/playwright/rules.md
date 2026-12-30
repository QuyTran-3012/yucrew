### Assertion bất đồng bộ
```json library-rule
{"id":"playwright-await","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"playwright.md","url":null,"accessed":null,"anchor":"PW-R01","source_digest":"84ba7ecf20fc73217a0d43dd8419883d0b82098636a3828423757acf3eb6098f","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["playwright-check-await"]}
```
Sai: `expect(status).toHaveText("Saved")`
Đúng: `await expect(status).toHaveText("Saved")`
Kiểm: test
Không áp dụng khi: Trả promise cho runner.

### Trạng thái thay đổi
```json library-rule
{"id":"playwright-web-first","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"playwright.md","url":null,"accessed":null,"anchor":"PW-R02","source_digest":"84ba7ecf20fc73217a0d43dd8419883d0b82098636a3828423757acf3eb6098f","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":["playwright-check-web-first"]}
```
Sai: `expect(await status.textContent()).toBe("Ready")`
Đúng: `await expect(status).toHaveText("Ready")`
Kiểm: test
Không áp dụng khi: Cần snapshot tức thời.

### Sẵn sàng giao diện
```json library-rule
{"id":"playwright-readiness","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"playwright.md","url":null,"accessed":null,"anchor":"PW-C08","source_digest":"84ba7ecf20fc73217a0d43dd8419883d0b82098636a3828423757acf3eb6098f","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `await page.waitForTimeout(1000); await save.click()`
Đúng: `await expect(status).toHaveText("Ready"); await save.click()`
Kiểm: test
Không áp dụng khi: Đo thời gian có oracle riêng. Khóa nút trước hydration; `networkidle` không chứng minh UI sẵn sàng.

### Đích thao tác
```json library-rule
{"id":"playwright-locator","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"playwright.md","url":null,"accessed":null,"anchor":"PW-R04","source_digest":"84ba7ecf20fc73217a0d43dd8419883d0b82098636a3828423757acf3eb6098f","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `await page.locator(".action").first().click()`
Đúng: `await page.getByRole("dialog").getByRole("button", { name: "Save", exact: true }).click()`
Kiểm: review
Không áp dụng khi: Vị trí là yêu cầu; dùng test ID nếu thiếu role.

### Oracle và lỗi
```json library-rule
{"id":"playwright-oracle","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"playwright.md","url":null,"accessed":null,"anchor":"PW-R05","source_digest":"84ba7ecf20fc73217a0d43dd8419883d0b82098636a3828423757acf3eb6098f","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `if (await banner.isVisible()) await expect(banner).toHaveText("Error")`
Đúng: `await expect(banner).toHaveText("Error")`
Kiểm: test
Không áp dụng khi: Test lỗi dùng `expect(promise).rejects`; không nuốt lỗi.

### Hành động cưỡng bức
```json library-rule
{"id":"playwright-force","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"playwright.md","url":null,"accessed":null,"anchor":"PW-R06","source_digest":"84ba7ecf20fc73217a0d43dd8419883d0b82098636a3828423757acf3eb6098f","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `await save.click({ force: true })`
Đúng: `await expect(overlay).toBeHidden(); await save.click()`
Kiểm: test
Không áp dụng khi: Test riêng sự kiện cưỡng bức.

### Dữ liệu test và worker
```json library-rule
{"id":"playwright-isolation","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"playwright.md","url":null,"accessed":null,"anchor":"PW-R07","source_digest":"84ba7ecf20fc73217a0d43dd8419883d0b82098636a3828423757acf3eb6098f","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `await request.delete("/test/items/all")`
Đúng: `const item = await createItem(test.info().parallelIndex); await deleteItem(item.id)`
Kiểm: test
Không áp dụng khi: Tài khoản chỉ đọc; namespace riêng từng test và worker.

### Trạng thái đăng nhập
```json library-rule
{"id":"playwright-auth","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"playwright.md","url":null,"accessed":null,"anchor":"PW-R08","source_digest":"84ba7ecf20fc73217a0d43dd8419883d0b82098636a3828423757acf3eb6098f","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `await context.storageState({ path: "tests/session.json" })`
Đúng: `await context.storageState({ path: authFile })`
Kiểm: review
Không áp dụng khi: State giả; authFile tạm, hạn chế quyền, không upload, phải xóa.

### Retry flaky
```json library-rule
{"id":"playwright-retry","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"playwright.md","url":null,"accessed":null,"anchor":"PW-R09","source_digest":"84ba7ecf20fc73217a0d43dd8419883d0b82098636a3828423757acf3eb6098f","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `retries: 5`
Đúng: `retries: 1, failOnFlakyTests: true`
Kiểm: test
Không áp dụng khi: Retry thu trace vẫn cần điều tra.

### Lời gọi mock
```json library-rule
{"id":"playwright-mock","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"playwright.md","url":null,"accessed":null,"anchor":"PW-R10","source_digest":"84ba7ecf20fc73217a0d43dd8419883d0b82098636a3828423757acf3eb6098f","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `await page.route("**/api/items", route => route.fulfill({ json: [] }))`
Đúng: `let calls = 0; await page.route("**/api/items", route => { calls++; return route.fulfill({ json: [] }); }); /* sau hành động */ expect(calls).toBe(1)`
Kiểm: test
Không áp dụng khi: Không mock endpoint; mock chỉ chứng minh UI.

### Context tự tạo
```json library-rule
{"id":"playwright-resources","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"playwright.md","url":null,"accessed":null,"anchor":"PW-R11","source_digest":"84ba7ecf20fc73217a0d43dd8419883d0b82098636a3828423757acf3eb6098f","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `const api = await request.newContext(); await seed(api)`
Đúng: `const api = await request.newContext(); try { await seed(api) } finally { await api.dispose() }`
Kiểm: test
Không áp dụng khi: Runner sở hữu fixture built-in.

### Ảnh baseline
```json library-rule
{"id":"playwright-baseline","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"playwright.md","url":null,"accessed":null,"anchor":"PW-R12","source_digest":"84ba7ecf20fc73217a0d43dd8419883d0b82098636a3828423757acf3eb6098f","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `playwright test --update-snapshots`
Đúng: `playwright test --update-snapshots=none`
Kiểm: review
Không áp dụng khi: Job tạo baseline; duyệt ảnh cùng OS, browser, font, cấu hình render.

### Giới hạn trace
```json library-rule
{"id":"playwright-trace","version":"1","scope":"code","level":"required","key":null,"value":null,"principles":[],"sources":[{"repository":"stack-research","path":"playwright.md","url":null,"accessed":null,"anchor":"PW-R14","source_digest":"84ba7ecf20fc73217a0d43dd8419883d0b82098636a3828423757acf3eb6098f","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `use: { trace: "on" }`
Đúng: `use: { trace: "retain-on-failure" }`
Kiểm: review
Không áp dụng khi: Điều tra cục bộ; dữ liệu giả, hạ tầng giới hạn TTL và quyền xem.

### Thiết kế fixture và page object
```json library-rule
{"id":"playwright-solid","version":"1","scope":"code","level":"advisory","key":null,"value":null,"principles":["S","O","L","I","D"],"sources":[{"repository":"stack-research","path":"playwright.md","url":null,"accessed":null,"anchor":"SOLID","source_digest":"84ba7ecf20fc73217a0d43dd8419883d0b82098636a3828423757acf3eb6098f","author":null,"license":null,"attribution":null,"scope":"Nghiên cứu nội bộ","parent_digest":null}],"checks":[]}
```
Sai: `const page = await browser.newPage() // trong page object`
Đúng: `const view = new ItemsPage(page) // fixture cấp page`
Kiểm: review
Không áp dụng khi: Test nhỏ gọi page trực tiếp. S: seed ở fixture; O: project trong config; L: fake giữ hợp đồng; I: helper nhận Locator; D: fixture cấp Page.
