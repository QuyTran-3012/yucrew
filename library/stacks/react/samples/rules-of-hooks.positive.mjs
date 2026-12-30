// Mẫu component theo dõi bản ghi.
import { useEffect } from 'react';

export function RecordFeed({ active, subscribe }) {
  useEffect(() => {
    if (active) return subscribe();
  }, [active, subscribe]);

  return active ? 'Watching' : 'Paused';
}
