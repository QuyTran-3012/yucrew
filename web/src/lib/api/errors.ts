export class ApiClientError extends Error {
  readonly code: string;

  constructor(code: string) {
    super(code);
    this.name = "ApiClientError";
    this.code = code;
  }
}

export function apiError(code: string): ApiClientError {
  return new ApiClientError(code);
}

export function isApiError(error: unknown, code: string): boolean {
  return error instanceof ApiClientError && error.code === code;
}

export function jsonObject(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

export function numberField(value: unknown, name: string): number | undefined {
  const result =
    typeof value === "object" && value !== null ? (value as Record<string, unknown>)[name] : undefined;
  return typeof result === "number" ? result : undefined;
}

export function stringField(value: unknown, name: string): string | undefined {
  const result =
    typeof value === "object" && value !== null ? (value as Record<string, unknown>)[name] : undefined;
  return typeof result === "string" ? result : undefined;
}
