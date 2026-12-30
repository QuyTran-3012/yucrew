type Job = { kind: 'queued' } | { kind: 'running' } | { kind: 'failed' };

function label(job: Job): string {
  switch (job.kind) {
    case 'queued':
      return 'Đang chờ';
    case 'running':
      return 'Đang chạy';
    case 'failed':
      return 'Thất bại';
    default: {
      const remaining: never = job;
      return remaining;
    }
  }
}

label({ kind: 'queued' });
