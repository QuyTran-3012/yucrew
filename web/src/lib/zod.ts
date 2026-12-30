import { z } from "zod";

// CSP cấm eval, mà zod thử `new Function` ngay khi dựng schema và lần thử đó thành một vi phạm trên trang.
// Mọi schema của web lấy `z` từ đây, nên cấu hình luôn chạy trước.
z.config({ jitless: true });

export { z };
