"use client";
import { createContext, useContext, useEffect, useSyncExternalStore } from "react";
import { en, type MessageKey } from "./en";
import { vi } from "./vi";
export type Locale = "en" | "vi";
const Context = createContext<{ locale: Locale; setLocale: (locale: Locale) => void }>({
  locale: "en",
  setLocale: () => {},
});
let sessionLocale: Locale | null = null;
const DEFAULT_KEY = "aegisflow.locale-default";
/** Ngôn ngữ chủ sở hữu đặt cho bản cài. Người đã tự chọn thì giữ lựa chọn của mình. */
export function rememberDefaultLocale(value: Locale | null) {
  try {
    if (localStorage.getItem(DEFAULT_KEY) === value) return;
    if (value) localStorage.setItem(DEFAULT_KEY, value);
    else localStorage.removeItem(DEFAULT_KEY);
    window.dispatchEvent(new Event("aegisflow-locale-change"));
  } catch {
    // Trình duyệt chặn lưu trữ: dùng tiếng Anh như trước.
  }
}
function subscribe(callback: () => void) {
  window.addEventListener("storage", callback);
  window.addEventListener("aegisflow-locale-change", callback);
  return () => {
    window.removeEventListener("storage", callback);
    window.removeEventListener("aegisflow-locale-change", callback);
  };
}
function snapshot(): Locale {
  if (sessionLocale !== null) return sessionLocale;
  try {
    const value = localStorage.getItem("aegisflow.locale") ?? localStorage.getItem(DEFAULT_KEY);
    return value === "vi" ? "vi" : "en";
  } catch {
    return sessionLocale ?? "en";
  }
}
export function LocaleProvider({ children }: { children: React.ReactNode }) {
  const locale = useSyncExternalStore<Locale>(subscribe, snapshot, () => "en");
  useEffect(() => {
    document.documentElement.lang = locale;
  }, [locale]);
  function change(value: Locale) {
    try {
      localStorage.setItem("aegisflow.locale", value);
      sessionLocale = null;
    } catch {
      sessionLocale = value;
    }
    window.dispatchEvent(new Event("aegisflow-locale-change"));
  }
  return <Context.Provider value={{ locale, setLocale: change }}>{children}</Context.Provider>;
}
export function useLocale() {
  return useContext(Context);
}
export function useT() {
  const { locale } = useLocale();
  return (key: MessageKey, params?: Record<string, string | number>) => {
    const message = (locale === "en" ? en : vi)[key];
    if (message === undefined) {
      const fallback = (locale === "en" ? en : vi).unknownValue;
      return fallback.replace("{code}", key.split(".").at(-1) ?? key);
    }
    let value: string =
      typeof message === "string"
        ? message
        : new Intl.PluralRules(locale).select(Number(params?.count ?? 0)) === "one"
          ? message.one
          : message.other;
    for (const [name, replacement] of Object.entries(params ?? {}))
      value = value.replaceAll(`{${name}}`, String(replacement));
    return value;
  };
}
