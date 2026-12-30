# Tổ chức TypeScript

Quy ước dưới đây nhường cấu trúc project. File mới dùng kebab-case.

Thư viện nhỏ:
```text
src/index.ts       API công khai
src/row.ts         type và parser của row
src/load-rows.ts   chức năng
test/row.test.ts   test
```
Giữ type và parser cùng file khi chúng thuộc một hợp đồng; tách khi có consumer hoặc vòng đời thay đổi riêng. Test API import entry; test nội bộ import file cần kiểm.

Ứng dụng hoặc workspace lớn:
```text
apps/web/src/bootstrap/            ghép adapter
packages/catalog/src/index.ts      API miền
packages/catalog/src/domain/       logic và type miền
packages/catalog/src/application/  use case và port
packages/catalog/src/adapters/     parser ngoài và adapter
packages/catalog/test/             test của package
```
Import theo chiều bootstrap → adapters → application → domain. Package khác chỉ import entry công khai; không import file nội bộ. App đơn đặt các thư mục miền dưới `src/<mien>/`.

Yêu cầu công cụ: khi khai `exports`, Node giới hạn các entry có thể import theo [package exports](https://nodejs.org/api/packages.html#package-entry-points). Project TypeScript được reference phải bật `composite` và declaration ([project references](https://www.typescriptlang.org/docs/handbook/project-references.html)). TypeScript không tự kiểm chiều import. Import tương đối dưới NodeNext phải ghi đuôi: `./row.js`, hoặc `./row.ts` khi Node chạy thẳng file nguồn; thiếu đuôi thì tsc báo TS2835.
