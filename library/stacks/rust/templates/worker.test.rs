use std::sync::Mutex;

use sample::worker::{Report, run};
use tokio::sync::{mpsc, oneshot};

#[tokio::test]
async fn finishes_accepted_jobs_after_stop() {
    let (sender, receiver) = mpsc::channel(2);
    let (stop, stopped) = oneshot::channel();
    let done = Mutex::new(Vec::new());
    sender.try_send(1).unwrap();
    sender.try_send(2).unwrap();
    assert!(sender.try_send(3).is_err());
    stop.send(()).unwrap();
    let report = run(receiver, stopped, async |job: u32| {
        assert!(sender.is_closed());
        done.lock().unwrap().push(job);
        Ok::<(), &str>(())
    })
    .await;
    assert_eq!(report, Report { completed: 2, failed: 0, first_error: None });
    assert_eq!(*done.lock().unwrap(), [1, 2]);
}

#[tokio::test]
async fn a_failed_job_is_counted_and_the_next_one_still_runs() {
    let (sender, receiver) = mpsc::channel(3);
    let (_stop, stopped) = oneshot::channel();
    for job in [1, 2, 3] {
        sender.try_send(job).unwrap();
    }
    drop(sender);
    let report = run(receiver, stopped, async |job: u32| {
        if job == 3 { Ok(()) } else { Err(format!("job {job}")) }
    })
    .await;
    assert_eq!(report, Report { completed: 1, failed: 2, first_error: Some("job 1".to_owned()) });
}
