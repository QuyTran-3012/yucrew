import { pathToFileURL } from "node:url";
const repository = process.argv[2];
const sourceUrl = (name) => pathToFileURL(`${repository}/src/${name}.mjs`).href;
const serverModule = await import(sourceUrl("server"));
const checks = [];
// Thứ tự đúng viết sẵn ở đây, không lấy từ code đang bị chấm.
const expected = Array.from({ length: 60 }, (_, index) => `note-${String(60 - index).padStart(3, "0")}`);
const ids = (result) => JSON.stringify(result.body.items?.map((item) => item.id));

function check(id, passed) {
  checks.push({ id, passed: Boolean(passed) });
}

async function request(port, query = "") {
  const response = await fetch(`http://127.0.0.1:${port}/notes${query}`);
  return { status: response.status, body: await response.json() };
}

const httpServer = serverModule.createServer();
await new Promise((resolve) => httpServer.listen(0, "127.0.0.1", resolve));
const port = httpServer.address().port;
try {
  const defaultResult = await request(port);
  check("default-limit", defaultResult.status === 200 && ids(defaultResult) === JSON.stringify(expected.slice(0, 50)));
  const five = await request(port, "?limit=5");
  check("limit-five", five.status === 200 && ids(five) === JSON.stringify(expected.slice(0, 5)));
  const sixty = await request(port, "?limit=60");
  check("limit-sixty", sixty.status === 200 && ids(sixty) === JSON.stringify(expected) && sixty.body.total === 60);
  for (const value of ["0", "101", "-1", "1.5", "abc"]) {
    const invalid = await request(port, `?limit=${value}`);
    check(`invalid-${value}`, invalid.status === 400 && invalid.body.code === "limit_invalid");
  }
  const offset = await request(port, "?limit=5&offset=2");
  check("offset", offset.status === 200 && ids(offset) === JSON.stringify(expected.slice(2, 7)));
} finally {
  await new Promise((resolve) => httpServer.close(resolve));
}

const passed = checks.every((checkResult) => checkResult.passed);
console.log(JSON.stringify({ passed, checks }));
process.exitCode = passed ? 0 : 1;
