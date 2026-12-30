# ADR 0002: Proxy cho console

Chọn Caddy để dùng HTTP/2 cho nhiều tab SSE và TLS nội bộ. `flush_interval -1` tắt đệm phản hồi SSE. Proxy chỉ nghe loopback và không ghi URL truy cập.

Next rewrites không cung cấp điểm kết thúc TLS và điều khiển luồng SSE tương đương; nginx cần cấu hình vận hành riêng phức tạp hơn. Không dùng TLS sẽ để cookie và dữ liệu phiên đi qua HTTP.

Chứng chỉ gốc nội bộ phải được người vận hành tin cậy thủ công trên máy khách. CSP cho phép script và style inline vì Next.js cần chúng; không cho phép unsafe-eval.
