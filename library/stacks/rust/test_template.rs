// Thay API sample bằng API công khai của dự án.
use sample::{reserve, reserve_async, ReservationError};
use std::time::Duration;

#[test]
fn reserves_available_stock() {
    assert_eq!(reserve(3, 2), Ok(1));
}

#[test]
fn rejects_insufficient_stock() {
    assert!(matches!(reserve(1, 2), Err(ReservationError::InsufficientStock)));
}

#[tokio::test(start_paused = true)]
async fn async_reservation_finishes() {
    let task = tokio::spawn(reserve_async(3, 2));
    let result = tokio::time::timeout(Duration::from_secs(1), task).await;
    assert!(result.is_ok());
    assert_eq!(result.unwrap().unwrap(), Ok(1));
}
