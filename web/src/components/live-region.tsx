"use client";
import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
const Context = createContext<(message: string) => void>(() => {});
export function LiveRegionProvider({ children }: { children: React.ReactNode }) {
  const [announcement, setAnnouncement] = useState("");
  const queue = useRef<string[]>([]);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const announce = useCallback((message: string) => {
    if (!message) return;
    queue.current.push(message);
    // The window starts at the first message, so a steady stream cannot postpone it forever.
    if (timer.current) return;
    setAnnouncement("");
    timer.current = setTimeout(() => {
      setAnnouncement(queue.current.join(". "));
      queue.current = [];
      timer.current = null;
    }, 2000);
  }, []);
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );
  return (
    <Context.Provider value={announce}>
      {children}
      <div role="status" aria-live="polite" aria-atomic="true" className="sr-only">
        {announcement}
      </div>
    </Context.Provider>
  );
}
export function useAnnounce() {
  return useContext(Context);
}
