// library-expected: cases/02.test.rs::flush_returns_the_orders_already_taken
use sample::batch::Batcher;
use tokio::sync::{Notify, mpsc};

#[tokio::test]
async fn flush_returns_the_orders_already_taken() {
    let (sender, receiver) = mpsc::channel(5);
    let mut batcher = Batcher::new(receiver, 5);
    let flush = Notify::new();
    for order in [11, 12, 13] {
        sender.send(order).await.unwrap();
    }
    let (batch, ()) = tokio::join!(batcher.next_batch(&flush), async {
        while sender.capacity() < sender.max_capacity() {
            tokio::task::yield_now().await;
        }
        flush.notify_one();
    });
    assert_eq!(batch, [11, 12, 13]);
}

#[tokio::test]
async fn full_batches_keep_their_order() {
    let (sender, receiver) = mpsc::channel(5);
    let mut batcher = Batcher::new(receiver, 2);
    let flush = Notify::new();
    for order in [11, 12, 13] {
        sender.send(order).await.unwrap();
    }
    drop(sender);
    assert_eq!(batcher.next_batch(&flush).await, [11, 12]);
    assert_eq!(batcher.next_batch(&flush).await, [13]);
}
