"use client";
import { createContext, useCallback, useContext, useRef, useState, type ReactNode } from "react";
import { Chat } from "./chat";

export type AskRequest = {
  projectId?: string | null;
  draftStage?: { id: string; name: string };
  ask?: { kind: "chat" | "explain"; text: string; screen: string };
};
type AskContext = { isOpen: boolean; openAsk(request?: AskRequest): void; close(): void };
const Context = createContext<AskContext | null>(null);
export function useAsk() {
  const value = useContext(Context);
  if (!value) throw new Error("AskProvider missing");
  return value;
}
export function useOptionalAsk() {
  return useContext(Context);
}
export function AskProvider({ children }: { children: ReactNode }) {
  const [isOpen, setOpen] = useState(false);
  const [request, setRequest] = useState<AskRequest>({});
  const [version, setVersion] = useState(0);
  const origin = useRef<HTMLElement | null>(null);
  const openAsk = useCallback((next?: AskRequest) => {
    origin.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (next) {
      setRequest(next);
      setVersion((v) => v + 1);
    }
    setOpen(true);
  }, []);
  const close = useCallback(() => {
    setOpen(false);
    const target = origin.current?.isConnected
      ? origin.current
      : document.querySelector<HTMLElement>("[data-ask-button]");
    setTimeout(() => target?.focus(), 0);
  }, []);
  return (
    <Context.Provider value={{ isOpen, openAsk, close }}>
      <div className="min-h-screen min-[1400px]:flex">
        <div className="min-w-0 flex-1">{children}</div>
        <Chat key={version} isOpen={isOpen} request={request} close={close} />
      </div>
    </Context.Provider>
  );
}
