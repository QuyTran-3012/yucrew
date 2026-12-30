use std::io;
use std::path::Path;

pub fn save_report(path: &Path, report: &str) -> io::Result<()> {
    std::fs::write(path, report)?;
    Ok(())
}

pub async fn refresh_report(path: &Path, report: &str) -> io::Result<()> {
    save_report(path, report)?;
    Ok(())
}

pub async fn publish(path: &Path, report: &str) -> io::Result<()> {
    refresh_report(path, report).await?;
    Ok(())
}
