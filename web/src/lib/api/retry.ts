/** Docker tạo hay xóa mạng cho một hộp là Chrome hủy mọi yêu cầu đang chạy, thường vài lần liền trong vài giây. */
const DELAYS = [300, 700, 1500, 3000];

/** Thử lại khi mất mạng giữa chừng. Lệnh ghi chỉ khi có khóa chống trùng: máy chủ trả lại kết quả cũ. */
export async function fetchRead(
  fetcher: typeof fetch,
  url: string,
  init: RequestInit,
  onRetry?: () => void,
): Promise<Response> {
  const safe = (init.method ?? "GET") === "GET" || new Headers(init.headers).has("Idempotency-Key");
  for (const delay of safe ? DELAYS : []) {
    try {
      const response = await fetcher(url, init);
      // Mạng có thể đứt khi nội dung mới về một nửa: đọc hết ở đây để lần đó cũng được thử lại.
      await response.clone().arrayBuffer();
      return response;
    } catch (error) {
      if (!(error instanceof TypeError)) throw error;
      onRetry?.();
      await new Promise((resolve) => setTimeout(resolve, delay));
    }
  }
  return fetcher(url, init);
}
