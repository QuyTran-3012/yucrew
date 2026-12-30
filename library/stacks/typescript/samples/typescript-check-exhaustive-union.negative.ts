// library-expected: TS2322
type Job = { kind: 'queued' } | { kind: 'running' } | { kind: 'failed' };

function label(job: Job): string {
  switch (job.kind) {
    case 'queued':
      return 'Đang chờ';
    case 'running':
      return 'Đang chạy';
    default: {
      const remaining: never = job;
      return remaining;
    }
  }
}

label({ kind: 'queued' });
