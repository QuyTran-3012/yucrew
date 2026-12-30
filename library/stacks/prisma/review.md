# Review

- Client, pool được dùng lại và đóng? (prisma-client)
- Ghi hàng loạt có selector đã kiểm và không bị `undefined` xóa? (prisma-scope) (prisma-undefined)
- Mọi ghi nguyên tử dùng cùng `tx`; callback có tránh mạng? (prisma-transaction) (prisma-transaction-time)
- Retry P2034 có giới hạn và chạy lại toàn callback? (prisma-retry)
- Upsert và P2002 có xử lý đúng khóa, giữ lỗi khác? (prisma-conflict)
- Query trong vòng lặp có đếm SQL? (prisma-queries)
- SQL thô có tham số hóa input và kiểm identifier? (prisma-raw)
- Migration có backfill, deploy đúng lệnh và shadow riêng? (prisma-migration) (prisma-deploy)
- Decimal, BigInt, Json và phân trang có hợp đồng? (prisma-boundary) (prisma-paging)
- Dependency có hẹp vừa đủ, mock giữ null; có tách lớp quá mức? (prisma-solid)
