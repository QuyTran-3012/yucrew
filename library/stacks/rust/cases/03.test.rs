// library-expected: cases/03.test.rs::writes_complete_record
use std::io::{self, Write};

#[derive(Default)]
struct ShortWriter(Vec<u8>);

impl Write for ShortWriter {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        let count = bytes.len().min(3);
        self.0.extend_from_slice(&bytes[..count]);
        Ok(count)
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

#[test]
fn writes_complete_record() {
    let mut writer = ShortWriter::default();
    sample::write_record(&mut writer, b"invoice").unwrap();
    assert_eq!(writer.0, b"invoice");
}
