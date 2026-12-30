import { useEffect } from 'react';

export function RecordFeed({ active, subscribe }) {
  useEffect(() => {
    subscribe('viewed');
  }, [subscribe]);

  if (!active) return 'Paused';
  return 'Watching';
}
