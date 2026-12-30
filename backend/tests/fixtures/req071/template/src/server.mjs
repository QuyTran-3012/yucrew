import { createServer as createHttpServer } from "node:http";
import seed from "../data/seed.json" with { type: "json" };
import { listNotes } from "./list-notes.mjs";

export function createServer(rows = seed) {
  return createHttpServer((request, response) => {
    const url = new URL(request.url, "http://127.0.0.1");
    if (request.method !== "GET" || url.pathname !== "/notes") {
      response.writeHead(404, { "content-type": "application/json" });
      response.end(JSON.stringify({ code: "not_found" }));
      return;
    }
    try {
      const limit = url.searchParams.has("limit") ? Number(url.searchParams.get("limit")) : undefined;
      const offset = url.searchParams.has("offset") ? Number(url.searchParams.get("offset")) : undefined;
      const result = listNotes(rows, { limit, offset });
      response.writeHead(200, { "content-type": "application/json" });
      response.end(JSON.stringify(result));
    } catch (error) {
      response.writeHead(400, { "content-type": "application/json" });
      response.end(JSON.stringify({ code: error.code ?? "request_invalid" }));
    }
  });
}
