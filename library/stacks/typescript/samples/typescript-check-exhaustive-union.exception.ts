type Job = { kind: 'queued' } | { kind: 'running' } | { kind: 'failed' };

function label(job: Job): string {
  switch (job.kind) {
    case 'queued':
    case 'running':
      return 'Chưa hoàn tất';
    case 'failed':
      return 'Thất bại';
    default: {
      const remaining: never = job;
      return remaining;
    }
  }
}

label({ kind: 'queued' });
