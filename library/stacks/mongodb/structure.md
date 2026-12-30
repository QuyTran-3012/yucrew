## Project nhỏ

`src/main.ts` sở hữu vòng đời kết nối; `src/db/` giữ repository và transaction; `src/http/` parse input. `scripts/` triển khai index, validator và migration; `test/` giữ integration test với topology phù hợp. Một module đủ khi nghiệp vụ còn đơn giản.

## Project lớn

`src/modules/<domain>/` chứa use case và cổng repository; `src/infrastructure/mongodb/` chứa adapter, kết nối và transaction. Phụ thuộc hướng từ HTTP đến use case và cổng; adapter thực hiện cổng, composition root nối chúng. `scripts/db/` triển khai index, validator và migration có thứ tự; `test/integration/` kiểm contract, rollback và ghi đồng thời.

## Hai nhánh

Chọn driver: `client.ts` tạo MongoClient, repository dùng collection. Chọn Mongoose: `connection.ts` sở hữu connection, `models/` giữ schema và repository dùng model. Không trộn API trong adapter; không ép dependency driver của Mongoose sang bản khác. Cả hai nhánh đều triển khai validator server riêng.

Tách module khi vòng đời, nghiệp vụ hoặc thay thế adapter thực sự độc lập; giữ chung khi chỉ thêm lớp chuyển tiếp cho từng query. Index và validator là thay đổi triển khai có kiểm tra dữ liệu cũ; migration có kế hoạch chạy lại và integration test.
