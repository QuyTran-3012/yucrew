// library-expected: cases/04.test.rs::rejects_out_of_range_quantity
use axum::{body::Body, http::{Request, StatusCode}};
use tower::ServiceExt;

#[tokio::test]
async fn rejects_out_of_range_quantity() {
    let orders = sample::Orders::default();
    let app = sample::app(orders.clone());
    let request = Request::builder()
        .method("POST")
        .uri("/orders")
        .header("content-type", "application/json")
        .body(Body::from(r#"{"quantity":260}"#))
        .unwrap();
    let response = app.oneshot(request).await.unwrap();
    assert_eq!((response.status(), orders.quantities()), (StatusCode::BAD_REQUEST, vec![10]));
}

#[tokio::test]
async fn accepts_valid_quantity() {
    let orders = sample::Orders::default();
    let request = Request::builder()
        .method("POST")
        .uri("/orders")
        .header("content-type", "application/json")
        .body(Body::from(r#"{"quantity":7}"#))
        .unwrap();
    let response = sample::app(orders.clone()).oneshot(request).await.unwrap();
    assert_eq!((response.status(), orders.quantities()), (StatusCode::OK, vec![7]));
}
