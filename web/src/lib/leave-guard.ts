/**
 * Chặn nút Back/Forward khi trang còn chữ chưa lưu.
 * popstate gửi thẳng tới window nên các hàm nghe chạy theo thứ tự đăng ký. File này được nạp
 * cùng khung trang, trước khi router của Next đăng ký, nên hàm ở đây chạy trước router.
 */
let guard: ((event: PopStateEvent) => void) | null = null;
if (typeof window !== "undefined") window.addEventListener("popstate", (event) => guard?.(event));

export function setLeaveGuard(next: (event: PopStateEvent) => void) {
  guard = next;
  return () => {
    if (guard === next) guard = null;
  };
}
