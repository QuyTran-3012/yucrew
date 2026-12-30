# Rà soát FastAPI

- Route async có gọi SDK chặn? (fastapi-route-io)
- Lỗi qua yield có bị nuốt, cleanup có chạy? (fastapi-yield-error)
- Service commit trước response thành công? (fastapi-transaction)
- Schema che secret và kiểm đúng dữ liệu? (fastapi-public-output)(fastapi-input-schema)(fastapi-validator)
- Tài nguyên được đóng và thiếu cấu hình chặn startup? (fastapi-lifespan)(fastapi-configuration)
- Việc bền và replay có được bảo đảm? (fastapi-background)(fastapi-idempotency)
- Người không có quyền trên object nhận 404? (fastapi-object-access)
- Test chạy lifespan và phục hồi override? (fastapi-test-lifespan)
- Call ngoài có deadline và giới hạn pool? (fastapi-deadline)
- Có tách quá nhiều tầng chỉ chuyển tiếp, hoặc fake vi phạm hợp đồng? (fastapi-solid)
