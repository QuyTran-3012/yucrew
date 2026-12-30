# Cú pháp

Playwright Test 1.64.1, TypeScript 5.9.3 strict, ESLint 9 và eslint-plugin-playwright 2.12.3. Mỗi đoạn đặt trong `test` async với `{ page }`, import `test, expect` từ `@playwright/test`. Kiểm từng đoạn bằng `tsc --noEmit`, ESLint và `playwright test --list`; không chạy browser, chưa kiểm hành vi runtime. Nguồn: `playwright.md`, mục Cú pháp và Rules, đối chiếu 1.64.0; mốc đầu không rõ trừ khi ghi bên dưới.

### Await assertion
Từ: đối chiếu 1.64.0. Nguồn: PW-R01.
```ts good
await expect(page.getByRole('status')).toHaveText('OK');
```
```ts old
expect(page.getByRole('status')).toHaveText('OK');
```
Công cụ báo: good qua cả ba; old ESLint `missing-playwright-await`, tsc và list qua.

### Trạng thái thay đổi
Từ: đối chiếu 1.64.0. Nguồn: PW-R02.
```ts good
await expect(page.getByRole('status')).toHaveText('OK');
```
```ts old
expect(await page.getByRole('status').textContent()).toBe('OK');
```
Công cụ báo: good qua cả ba; old ESLint `prefer-web-first-assertions`, tsc và list qua.

### Chờ giao diện
Từ: đối chiếu 1.64.0. Nguồn: PW-R03.
```ts good
await expect(page.getByRole('status')).toBeVisible();
```
```ts old
await page.waitForTimeout(1000);
```
Công cụ báo: good qua cả ba; old ESLint `no-wait-for-timeout`, tsc và list qua.

### Mạng yên
Từ: đối chiếu 1.64.0. Nguồn: PW-R03; networkidle không chứng minh UI sẵn sàng.
```ts good
await expect(page.getByRole('status')).toBeVisible();
```
```ts old
await page.waitForLoadState('networkidle');
```
Công cụ báo: good qua cả ba; old ESLint `no-networkidle`, tsc và list qua.

### Click có thể thao tác
Từ: đối chiếu 1.64.0. Nguồn: PW-R06.
```ts good
await page.getByRole('button').click();
```
```ts old
await page.getByRole('button').click({ force: true });
```
Công cụ báo: good qua cả ba; old ESLint `no-force-option`, tsc và list qua.

### Tên API TypeScript
Từ: đối chiếu 1.64.0. Nguồn: mục Cú pháp.
```ts good
await page.getByLabel('Title').fill('x');
```
```ts old
await page.get_by_label('Title').fill('x');
```
Công cụ báo: good qua cả ba; old tsc TS2551, ESLint và list qua.

### Bước bất đồng bộ
Từ: đối chiếu 1.64.0. Nguồn: mục Cú pháp.
```ts good
await test.step('save', async () => { await page.getByRole('button').click(); });
```
```ts old
test.step('save', async () => { await page.getByRole('button').click(); });
```
Công cụ báo: good qua cả ba; old ESLint `missing-playwright-await`, tsc và list qua.

### Locator
Từ: locator 1.14. Nguồn: mục Cú pháp, PW-R04.
```ts good
await page.getByRole('button').click();
```
```ts old
await page.$('button');
```
Công cụ báo: good qua cả ba; old ESLint `no-element-handle`, tsc và list qua.
