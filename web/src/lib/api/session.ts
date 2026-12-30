import { fetchRead } from "./retry";

type Options = { origin: string; fetch: typeof fetch };

type LoginResult = { kind: "ok" } | { kind: "invalid" } | { kind: "throttled"; retryAfterSeconds: number };

export function createSessionClient(options: Options) {
  const url = `${options.origin}/api/v1/session`;
  async function request(init?: RequestInit): Promise<Response> {
    try {
      const response = await fetchRead(options.fetch, url, { ...init, credentials: "same-origin" });
      if (response.status >= 500) throw new Error("response_lost");
      return response;
    } catch {
      throw new Error("response_lost");
    }
  }
  return {
    async localAvailable(): Promise<boolean> {
      const response = await options.fetch(`${url}/local`, { credentials: "same-origin" });
      if (!response.ok) return false;
      return (await response.json()).available === true;
    },
    async localLogin(): Promise<void> {
      const response = await options.fetch(`${url}/local`, { method: "POST", credentials: "same-origin" });
      if (!response.ok) throw new Error("response_lost");
    },
    async login(password: string): Promise<LoginResult> {
      const response = await request({
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      });
      if (response.ok) return { kind: "ok" };
      if (response.status === 401) return { kind: "invalid" };
      if (response.status === 429) {
        const value = Number(response.headers.get("Retry-After"));
        return { kind: "throttled", retryAfterSeconds: value > 0 ? value : 60 };
      }
      throw new Error("response_lost");
    },
    async logout(): Promise<void> {
      const session = await request();
      if (session.status === 401) return;
      if (!session.ok) throw new Error("response_lost");
      let token: unknown;
      try {
        token = (await session.json()).csrfToken;
      } catch {
        throw new Error("response_lost");
      }
      if (typeof token !== "string" || !token) throw new Error("response_lost");
      const response = await request({ method: "DELETE", headers: { "X-CSRF-Token": token } });
      if (response.status !== 204 && response.status !== 401) throw new Error("response_lost");
    },
  };
}
