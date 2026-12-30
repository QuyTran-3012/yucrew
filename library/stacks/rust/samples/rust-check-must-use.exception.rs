use std::io;
use std::path::Path;

pub fn replace_report(path: &Path, report: &str) -> io::Result<()> {
    let temporary = path.with_extension("tmp");
    let written = std::fs::write(&temporary, report).and_then(|()| std::fs::rename(&temporary, path));
    if written.is_err() {
        // Chỉ dọn file tạm; lỗi ghi ban đầu mới là lỗi cần báo.
        let _ = std::fs::remove_file(&temporary);
    }
    written
}
