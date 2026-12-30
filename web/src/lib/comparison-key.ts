export function parseComparisonKey(text: string) {
  const parts = text.split("|");
  if (parts.length !== 6 || parts.some((part) => !part)) return null;
  try {
    const [route, state, viewport, locale, theme, fixtureVersion] = parts.map(decodeURIComponent);
    return { route, state, viewport, locale, theme, fixtureVersion };
  } catch {
    return null;
  }
}

/** Tên đọc được của một khóa; khóa lạ giữ nguyên chữ. */
export function comparisonName(key: string) {
  const parts = parseComparisonKey(key);
  return parts ? [parts.route, parts.state, parts.viewport, parts.locale, parts.theme].join(" · ") : key;
}
