// library-expected: react-hooks/exhaustive-deps
import { useEffect } from 'react';

export function RecordTitle({ title, publish }) {
  useEffect(() => {
    publish(title);
  }, [publish]);

  return title;
}
