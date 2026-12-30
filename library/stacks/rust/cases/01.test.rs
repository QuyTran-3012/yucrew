// library-expected: cases/01.test.rs::a_wrong_price_fails_the_import
use sample::import::{ImportError, import_all};

fn files(contents: &[&str]) -> Vec<String> {
    contents.iter().map(ToString::to_string).collect()
}

#[tokio::test]
async fn a_wrong_price_fails_the_import() {
    let result = import_all(files(&["100\n250", "300\n12,5"])).await;
    assert_eq!(result, Err(ImportError::InvalidPrice { line: 2 }));
}

#[tokio::test]
async fn good_files_are_counted() {
    assert_eq!(import_all(files(&["100\n250", "300"])).await, Ok(2));
}
