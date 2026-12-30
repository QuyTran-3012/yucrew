// Mẫu component theo dõi bản ghi.
import { useEffect } from 'react';

export function RecordTitle({ title, publish }) {
  useEffect(() => {
    publish(title);
  }, [publish, title]);

  return title;
}
