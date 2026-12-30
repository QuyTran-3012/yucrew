use std::sync::Arc;

use axum::{
    body::{Body, to_bytes},
    http::{Request, StatusCode},
};
use sample::handler::{ItemStore, router};
use tower::ServiceExt;

struct Shelf;

impl ItemStore for Shelf {
    type Error = &'static str;

    async fn find_name(&self, id: u64) -> Result<Option<String>, Self::Error> {
        match id {
            7 => Ok(Some("book".to_owned())),
            8 => Err("password of the database"),
            _ => Ok(None),
        }
    }
}

async fn call(path: &str) -> (StatusCode, String) {
    let request = Request::builder().uri(path).body(Body::empty()).unwrap();
    let response = router(Arc::new(Shelf)).oneshot(request).await.unwrap();
    let status = response.status();
    let body = to_bytes(response.into_body(), 1024).await.unwrap();
    (status, String::from_utf8(body.to_vec()).unwrap())
}

#[tokio::test]
async fn finds_the_item_of_the_path() {
    assert_eq!(call("/items/7").await, (StatusCode::OK, "book".to_owned()));
}

#[tokio::test]
async fn refuses_an_unknown_and_a_wrong_id() {
    assert_eq!(call("/items/9").await, (StatusCode::NOT_FOUND, "item not found".to_owned()));
    assert_eq!(call("/items/seven").await.0, StatusCode::BAD_REQUEST);
}

#[tokio::test]
async fn failure_is_not_a_missing_item_and_shows_no_detail() {
    let answer = call("/items/8").await;
    assert_eq!(answer, (StatusCode::INTERNAL_SERVER_ERROR, "internal error".to_owned()));
}
