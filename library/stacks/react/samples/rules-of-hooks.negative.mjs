// library-expected: react-hooks/rules-of-hooks
import { useEffect } from 'react';

export function RecordFeed({ active, subscribe }) {
  if (active) {
    useEffect(() => subscribe(), [subscribe]);
  }

  return active ? 'Watching' : 'Paused';
}
