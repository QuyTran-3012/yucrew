import { expect, it, vi } from "vitest";
import { assignmentsApi } from "./assignments-client";

it("sends the list ETag when resetting assignments", async () => {
  const request = vi
    .fn()
    .mockResolvedValueOnce(
      new Response(JSON.stringify({ rows: [], automatic: [], options: [], sameModel: false }), {
        headers: { ETag: '"list:1"' },
      }),
    )
    .mockResolvedValueOnce(new Response(JSON.stringify({ kind: "recorded", value: { removed: 0 } })));
  const client = assignmentsApi({
    request,
    json: (response) => response.json(),
    token: async () => "csrf",
    forgetToken() {},
    online: () => true,
  });
  const view = await client.assignments();
  await client.resetAssignments({ rows: [], etag: view.etag }, "key");
  expect(request.mock.calls[1][1].headers["If-Match"]).toBe('"list:1"');
  expect(JSON.parse(request.mock.calls[1][1].body)).toEqual({ rows: [] });
});
