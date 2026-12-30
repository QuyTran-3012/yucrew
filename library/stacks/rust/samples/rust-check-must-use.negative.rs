// library-expected: unused_must_use
use std::io;
use std::path::Path;

pub fn save_report(path: &Path, report: &str) -> io::Result<()> {
    std::fs::write(path, report)
}

pub fn publish(path: &Path, report: &str) -> io::Result<()> {
    save_report(path, report);
    Ok(())
}
