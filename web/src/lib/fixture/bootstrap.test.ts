import { webcrypto } from "node:crypto";
import { expect, it } from "vitest";
import { createHarness } from "./test-harness";
Object.defineProperty(globalThis.crypto, "subtle", { value: webcrypto.subtle, configurable: true });

it("derives previews and comparison from options", async () => {
  const client = createHarness().client;
  const [template] = await client.bootstrapTemplates();
  const base = {
    template: template.id,
    version: template.version,
    profile: "P1",
    options: { project_name: "Demo", package_name: "demo", description: "", integrations: [], domains: [] },
  };
  const p1 = await client.bootstrapPreview(base);
  const p2 = await client.bootstrapPreview({ ...base, profile: "P2" });
  expect(p2.files.map((f) => f.path)).toEqual(p1.files.map((f) => f.path));
  const withIntegration = { ...base, profile: "P2", options: { ...base.options, integrations: ["mail"] } };
  const p2mail = await client.bootstrapPreview(withIntegration);
  expect(p2mail.digest).not.toBe(p2.digest);
  expect((await client.bootstrapCompare(base, withIntegration)).added.length).toBeGreaterThan(0);
  await expect(client.bootstrapPreview({ ...base, profile: "P3" })).rejects.toThrow("domains_required");
  expect(
    (await client.bootstrapPreview({ ...base, options: { ...base.options, description: "Changed" } })).digest,
  ).not.toBe(p1.digest);
});

it("uses SHA-256 for simulated file content", async () => {
  const { createHash } = await import("node:crypto");
  const client = createHarness().client;
  const result = await client.bootstrapPreview({
    template: "next-web",
    version: "1.0.1",
    profile: "P1",
    options: { project_name: "Demo", package_name: "demo", description: "", integrations: [], domains: [] },
  });
  const file = result.files[0];
  expect(file.sha256).toBe(createHash("sha256").update(file.content!).digest("hex"));
});

it("rejects unknown options like the API", async () => {
  const client = createHarness().client;
  await expect(
    client.bootstrapPreview({
      template: "next-web",
      version: "1.0.1",
      profile: "P1",
      options: {
        project_name: "Demo",
        package_name: "demo",
        description: "",
        integrations: [],
        domains: [],
        unknown: "x",
      },
    }),
  ).rejects.toThrow("invalid_option");
});

it("checks a target and replays an agreement with the same key", async () => {
  const client = createHarness({ scenario: "pending" }).client;
  const input = {
    template: "next-web",
    version: "1.0.1",
    profile: "P1",
    options: { project_name: "Demo", package_name: "demo", description: "" },
    target: { owner: "example", name: "demo", visibility: "private" as const, branch: "main" },
  };
  const checked = await client.bootstrapTarget(input);
  expect(checked.target).toEqual(input.target);
  const body = {
    ...input,
    consentDigest: checked.consentDigest,
    allowedOperations: checked.operations.map((operation) => operation.code),
  };
  const first = await client.agreeBootstrap(body, "one-key");
  expect(await client.agreeBootstrap(body, "one-key")).toEqual(first);
  expect((await client.bootstrapIntent(first.intentId)).status).toBe("agreed");
});

it("refuses agreement while creation is off", async () => {
  const client = createHarness().client;
  const input = {
    template: "next-web",
    version: "1.0.1",
    profile: "P1",
    options: { project_name: "Demo", package_name: "demo", description: "" },
    target: { owner: "example", name: "demo", visibility: "private" as const, branch: "main" },
  };
  const checked = await client.bootstrapTarget(input);
  await expect(
    client.agreeBootstrap(
      {
        ...input,
        consentDigest: checked.consentDigest,
        allowedOperations: checked.operations.map((op) => op.code),
      },
      "off-key",
    ),
  ).rejects.toThrow("bootstrap_off");
});

it("advances an intent only when the test helper is called", async () => {
  const { advanceBootstrapIntent } = await import("./bootstrap");
  const client = createHarness({ scenario: "pending" }).client;
  const input = {
    template: "next-web",
    version: "1.0.1",
    profile: "P1",
    options: { project_name: "Demo", package_name: "demo", description: "" },
    target: { owner: "example", name: "demo", visibility: "private" as const, branch: "main" },
  };
  const checked = await client.bootstrapTarget(input);
  const { intentId } = await client.agreeBootstrap(
    {
      ...input,
      consentDigest: checked.consentDigest,
      allowedOperations: checked.operations.map((op) => op.code),
    },
    "progress-key",
  );
  expect((await client.bootstrapIntent(intentId)).status).toBe("agreed");
  advanceBootstrapIntent(intentId, "stopped", "seed_conflict");
  expect((await client.bootstrapIntent(intentId)).stopCode).toBe("seed_conflict");
});

it("rejects reuse of a key with a different target", async () => {
  const client = createHarness({ scenario: "pending" }).client;
  const input = {
    template: "next-web",
    version: "1.0.1",
    profile: "P1",
    options: { project_name: "Demo", package_name: "demo", description: "" },
    target: { owner: "example", name: "demo", visibility: "private" as const, branch: "main" },
  };
  const checked = await client.bootstrapTarget(input);
  const body = {
    ...input,
    consentDigest: checked.consentDigest,
    allowedOperations: checked.operations.map((op) => op.code),
  };
  await client.agreeBootstrap(body, "same-key");
  await expect(
    client.agreeBootstrap({ ...body, target: { ...body.target, name: "other" } }, "same-key"),
  ).rejects.toThrow("idempotency_conflict");
});
