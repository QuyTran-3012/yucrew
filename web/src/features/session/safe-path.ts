export function safePath(value: string | null): string {
  if (!value || !value.startsWith("/") || value.startsWith("//") || /[\\\x00-\x1f\x7f]/.test(value))
    return "/overview";
  try {
    const url = new URL(value, "https://aegisflow.invalid");
    if (url.origin !== "https://aegisflow.invalid" || url.pathname === "/login") return "/overview";
    return value;
  } catch {
    return "/overview";
  }
}
