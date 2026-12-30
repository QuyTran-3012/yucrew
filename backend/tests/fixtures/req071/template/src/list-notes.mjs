export function listNotes(rows, { limit, offset } = {}) {
  const requestedLimit = limit === undefined ? 25 : limit;
  if (
    typeof requestedLimit !== "number" ||
    !Number.isInteger(requestedLimit) ||
    requestedLimit < 1 ||
    requestedLimit > 100
  ) {
    const error = new RangeError("limit must be an integer from 1 to 100");
    error.code = "limit_invalid";
    throw error;
  }
  const requestedOffset = offset === undefined ? 0 : offset;
  if (
    typeof requestedOffset !== "number" ||
    !Number.isInteger(requestedOffset) ||
    requestedOffset < 0
  ) {
    const error = new RangeError("offset must be a non-negative integer");
    error.code = "offset_invalid";
    throw error;
  }
  const ordered = [...rows].sort(
    (left, right) =>
      right.createdAt.localeCompare(left.createdAt) || right.id.localeCompare(left.id),
  );
  return { items: ordered.slice(requestedOffset, requestedOffset + requestedLimit), total: rows.length };
}
