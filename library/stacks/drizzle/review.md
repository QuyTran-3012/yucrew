# Rà soát Drizzle

- Thiếu khóa có bị từ chối trước update/delete? (drizzle-scope)
- Mọi ghi dùng tx, được đợi, không gọi mạng? (drizzle-transaction)(drizzle-await)
- SQL đầu vào có tham số và raw chỉ từ allow-list? (drizzle-sql)
- Unique và cause được xử lý đúng, retry đúng mã? (drizzle-conflict)
- Migration thử hàng cũ, rename và journal được review? (drizzle-migration)(drizzle-history)
- Có đếm statement khi tải nhiều hàng? (drizzle-queries)
- Pool có một chủ, client được release khi lỗi? (drizzle-pool)
- Relations có FK khi cần, mode số và thời gian đúng contract? (drizzle-relations)(drizzle-types)
- Có tách quá nhiều tầng chỉ chuyển tiếp? (drizzle-solid)
