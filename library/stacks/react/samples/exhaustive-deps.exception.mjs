import { useEffect, useRef } from 'react';

export function RecordTitle({ title, publish }) {
  const initialTitle = useRef(title);
  useEffect(() => {
    publish(initialTitle.current);
  }, [publish]);

  return title;
}
