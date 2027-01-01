import type { Storage } from "./storage";
import { canonical } from "./state";
import type { BootstrapInput, BootstrapPreview, BootstrapTemplate, StudioClient } from "../studio-client";

const inputs: BootstrapTemplate["inputs"] = [
  {
    name: "project_name",
    type: "string",
    maxLength: 80,
    pattern: "^[^\\x00-\\x1f\\x7f]{1,80}$",
    mayBeEmpty: false,
  },
  {
    name: "package_name",
    type: "string",
    maxLength: 80,
    pattern: "^[a-z0-9][a-z0-9-]{0,79}$",
    mayBeEmpty: false,
  },
  {
    name: "description",
    type: "string",
    maxLength: 200,
    pattern: "^[^\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f\\x7f]{0,200}$",
    mayBeEmpty: true,
  },
  ...["integrations", "domains"].map((name) => ({
    name,
    type: "list",
    maxLength: 40,
    pattern: "^[a-z][a-z0-9-]{0,39}$",
    mayBeEmpty: true,
  })),
];
const template: BootstrapTemplate = {
  id: "next-web",
  version: "1.0.1",
  stack: "nextjs-typescript",
  profiles: ["P1", "P2", "P3"],
  inputs,
};
async function digest(value: string): Promise<string> {
  const bytes = new TextEncoder().encode(value);
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(hash), (part) => part.toString(16).padStart(2, "0")).join("");
}
async function preview(body: BootstrapInput): Promise<BootstrapPreview> {
  if (body.template !== template.id || body.version !== template.version)
    throw new Error("template_not_found");
  if (!template.profiles.includes(body.profile)) throw new Error("profile_invalid");
  if (Object.keys(body.options).some((key) => !inputs.some((spec) => spec.name === key)))
    throw new Error("invalid_option");
  for (const spec of inputs) {
    const value = body.options[spec.name];
    const values = spec.type === "list" ? (value ?? []) : [value];
    if (
      !Array.isArray(values) ||
      values.length > 20 ||
      new Set(values).size !== values.length ||
      values.some(
        (v) => typeof v !== "string" || v.length > spec.maxLength || !new RegExp(spec.pattern).test(v),
      )
    ) {
      throw Object.assign(new Error("invalid_option"), { input: spec.name });
    }
  }
  const domains = (body.options.domains ?? []) as string[];
  if (body.profile === "P3" && !domains.length) throw new Error("domains_required");
  const extra =
    body.profile === "P2"
      ? (body.options.integrations as string[]).map((x) => `src/adapters/${x}/index.ts`)
      : body.profile === "P3"
        ? domains.map((x) => `src/domains/${x}/index.ts`)
        : [];
  const paths = ["src/app/page.tsx", "src/features/index.ts", "src/shared/index.ts", ...extra].sort();
  const files = await Promise.all(
    paths.map(async (path) => {
      const content =
        path === "src/app/page.tsx"
          ? JSON.stringify({
              project: body.options.project_name,
              package: body.options.package_name,
              description: body.options.description,
            })
          : `// ${path}\n`;
      return {
        path,
        content,
        size: new TextEncoder().encode(content).length,
        sha256: await digest(content),
        reason: null,
      };
    }),
  );
  const permissions: BootstrapPreview["permissions"] = {
    hosts: [{ value: "registry.npmjs.org", reason: "package_registry" }],
    commands: [{ name: "build", argv: ["npm", "run", "build"], reason: "scaffold_check" }],
    rules: [{ value: "project-boundaries", reason: "template_rule" }],
    skills: [{ value: "nextjs-project", reason: "template_skill" }],
    github: [{ value: "contents", reason: "repository_creation" }],
  };
  return {
    digest: await digest(
      canonical({ body, files: files.map(({ path, sha256 }) => ({ path, sha256 })), permissions }),
    ),
    template: body.template,
    version: body.version,
    options: { ...body.options, profile: body.profile },
    files,
    diagram: {
      nodes: paths.map((x) => x.split("/").slice(0, -1).join("/")),
      edges: [],
      forbidden: [{ from: "src/shared", may_not_import: ["src/app"], isolate_children: false }],
    },
    permissions,
    creation: "off",
    plan: [
      {
        key: "base",
        title: "Project base",
        allowedFiles: paths.filter((path) => !extra.includes(path)),
        dependencies: [],
        checks: ["build"],
      },
      ...extra.map((path) => ({
        key: path.split("/").slice(0, 3).join("/"),
        title: path.split("/").slice(0, 3).join("/"),
        allowedFiles: [path],
        dependencies: ["base"],
        checks: ["build"],
      })),
    ],
  };
}
const stores = new Map<string, Storage>();
const storageKey = "aegisflow-bootstrap-intents";
type Data = {
  intents: Record<string, import("../studio-client").BootstrapIntent>;
  keys: Record<string, { id: string; body: string }>;
};
function read(storage: Storage): Data {
  try {
    return JSON.parse(storage.getItem(storageKey) ?? '{"intents":{},"keys":{}}') as Data;
  } catch {
    return { intents: {}, keys: {} };
  }
}
function write(storage: Storage, data: Data) {
  storage.setItem(storageKey, JSON.stringify(data));
}
export async function previewForIntent(storage: Storage, id: string): Promise<BootstrapPreview | null> {
  const receipt = Object.values(read(storage).keys).find((entry) => entry.id === id);
  return receipt ? preview(JSON.parse(receipt.body) as BootstrapInput) : null;
}
export function advanceBootstrapIntent(
  id: string,
  status: "active" | "done" | "stopped",
  stopCode: string | null = null,
) {
  const storage = stores.get(id) ?? (typeof window !== "undefined" ? window.localStorage : undefined);
  if (!storage) throw new Error("not_found");
  const data = read(storage);
  const intent = data.intents[id];
  if (!intent) throw new Error("not_found");
  data.intents[id] = {
    ...intent,
    status,
    stopCode,
    operations: intent.operations.map((op, index) => ({
      ...op,
      status:
        status === "done" || (status === "active" && index === 0)
          ? "confirmed"
          : status === "active"
            ? "intended"
            : op.status,
    })),
    ...(status === "done"
      ? {
          repositoryUrl: `https://github.com/${intent.target.owner}/${intent.target.name}`,
          seedCommit: "a".repeat(40),
        }
      : {}),
  };
  write(storage, data);
}
export function bootstrapFixture(options: {
  online(): boolean;
  scenario?: string;
  storage: Storage;
}): Pick<
  StudioClient,
  | "bootstrapTemplates"
  | "bootstrapPreview"
  | "bootstrapCompare"
  | "bootstrapTarget"
  | "agreeBootstrap"
  | "bootstrapIntent"
> {
  function check() {
    if (!options.online() || options.scenario === "offline") throw new Error("response_lost");
    if (options.scenario === "error") throw new Error("templates_unavailable");
  }

  return {
    async bootstrapTarget(input) {
      check();
      const result = await preview(input);
      const { target } = input;
      if (
        !/^[a-zA-Z0-9-]+$/.test(target.owner) ||
        !/^[a-zA-Z0-9_.-]+$/.test(target.name) ||
        !target.branch ||
        target.name === ".git" ||
        target.name.includes("..") ||
        target.branch.includes("..")
      )
        throw new Error("invalid_target");
      return {
        target,
        seed: { path: "README.md", text: `# ${target.name}\n` },
        operations: [{ code: "create_repository" }, { code: "create_seed" }],
        consentDigest: await digest(canonical(input)),
        creation: options.scenario === "pending" ? "available" : result.creation,
      };
    },
    async agreeBootstrap(input, key) {
      check();
      const data = read(options.storage);
      const previous = data.keys[key];
      if (previous) {
        if (previous.body !== canonical(input)) throw new Error("idempotency_conflict");
        return { intentId: previous.id };
      }
      const { consentDigest, allowedOperations, ...targetInput } = input;
      if (
        consentDigest !== (await digest(canonical(targetInput))) ||
        allowedOperations.join(",") !== "create_repository,create_seed"
      )
        throw new Error("consent_changed");
      if (options.scenario !== "pending") throw new Error("bootstrap_off");
      const id = `intent-${crypto.randomUUID()}`;
      data.keys[key] = { id, body: canonical(input) };
      data.intents[id] = {
        id,
        target: input.target,
        status: "agreed",
        stopCode: null,
        repository: "none",
        operations: input.allowedOperations.map((code) => ({ code, status: null })),
      };
      write(options.storage, data);
      stores.set(id, options.storage);
      return { intentId: id };
    },
    async bootstrapIntent(id) {
      check();
      const intent = read(options.storage).intents[id];
      if (!intent) throw new Error("not_found");
      return intent;
    },
    async bootstrapTemplates() {
      check();
      return options.scenario === "empty" ? [] : [template];
    },
    async bootstrapPreview(input) {
      check();
      const result = await preview(input);
      return options.scenario === "pending" ? { ...result, creation: "available" } : result;
    },
    async bootstrapCompare(left, right) {
      check();
      const [a, b] = await Promise.all([preview(left), preview(right)]);
      const difference = (x: string[], y: string[]) => [
        ...x.filter((v) => !y.includes(v)),
        ...y.filter((v) => !x.includes(v)),
      ];
      return {
        added: b.files.filter((f) => !a.files.some((v) => v.path === f.path)).map((f) => f.path),
        removed: a.files.filter((f) => !b.files.some((v) => v.path === f.path)).map((f) => f.path),
        changed: b.files
          .filter((f) => a.files.some((v) => v.path === f.path && v.sha256 !== f.sha256))
          .map((f) => f.path),
        commands: difference(
          a.permissions.commands.map((v) => v.name),
          b.permissions.commands.map((v) => v.name),
        ),
        hosts: difference(
          a.permissions.hosts.map((v) => v.value),
          b.permissions.hosts.map((v) => v.value),
        ),
        rules: difference(
          a.permissions.rules.map((v) => v.value),
          b.permissions.rules.map((v) => v.value),
        ),
        skills: difference(
          a.permissions.skills.map((v) => v.value),
          b.permissions.skills.map((v) => v.value),
        ),
      };
    },
  };
}
