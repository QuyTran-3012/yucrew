import type { Conflicts, RequestView, StudioSnapshot } from "../studio-client";

function kind(path: string): string | null {
  const lower = path.toLowerCase();
  const parts = lower.split("/");
  const name = parts.at(-1) ?? "";
  if (parts.some((part) => ["migrations", "alembic", "prisma"].includes(part))) return "migration";
  if (
    [
      "package.json",
      "package-lock.json",
      "pnpm-lock.yaml",
      "yarn.lock",
      "bun.lock",
      "pyproject.toml",
      "uv.lock",
      "poetry.lock",
      "pipfile",
      "pipfile.lock",
      "go.mod",
      "go.sum",
      "cargo.toml",
      "cargo.lock",
      "gemfile",
      "gemfile.lock",
      "composer.json",
      "composer.lock",
    ].includes(name) ||
    (name.startsWith("requirements") && name.endsWith(".txt"))
  )
    return "dependencies";
  if (
    [
      "setup.cfg",
      "tox.ini",
      "pytest.ini",
      "conftest.py",
      "makefile",
      ".npmrc",
      ".nvmrc",
      ".tool-versions",
      ".gitlab-ci.yml",
      "agents.md",
      "claude.md",
    ].includes(name) ||
    name.startsWith("dockerfile") ||
    name.startsWith("tsconfig") ||
    /\.config\.(js|cjs|mjs|ts|cts|mts|json)$/.test(name) ||
    parts.includes(".github") ||
    parts.includes(".claude")
  )
    return "tooling";
  return null;
}
function mayOverlap(a: string, b: string) {
  if (a === b) return true;
  const prefix = (value: string) => value.split(/[?*[]/, 1)[0];
  const left = prefix(a);
  const right = prefix(b);
  return (
    (left.length < a.length || right.length < b.length) && (left.startsWith(right) || right.startsWith(left))
  );
}
function paths(request: RequestView) {
  return [...new Set(request.plans.at(-1)?.data.tasks.flatMap((task) => task.allowed_files) ?? [])];
}
export function fixtureConflicts(
  snapshot: StudioSnapshot,
  requestId: string,
  edges: Map<string, { needs: string[] }>,
): Conflicts {
  const own = snapshot.requests.find((r) => r.data.request_id === requestId);
  if (!own) throw new Error("project_unavailable");
  const plan = own.plans.at(-1);
  if (!plan) return { planVersion: null, items: [] };
  const ownPaths = paths(own);
  const reaches = (start: string, target: string): boolean => {
    const seen = new Set<string>();
    const queue = [start];
    while (queue.length) {
      const id = queue.pop()!;
      if (id === target) return true;
      if (seen.has(id)) continue;
      seen.add(id);
      queue.push(...(edges.get(`${snapshot.projectId}:${id}`)?.needs ?? []));
    }
    return false;
  };
  const items: Conflicts["items"] = [];
  for (const other of snapshot.requests) {
    if (
      other.data.request_id === requestId ||
      other.draft ||
      ["merged", "cancelled", "failed"].includes(other.data.status)
    )
      continue;
    const otherPlan = other.plans.at(-1);
    if (!otherPlan) continue;
    const otherPaths = paths(other);
    const files: [string, string][] = ownPaths.flatMap((a) =>
      otherPaths.filter((b) => mayOverlap(a, b)).map((b): [string, string] => [a, b]),
    );
    const shared = [
      ...new Set(
        ownPaths.map(kind).filter((v): v is string => v !== null && otherPaths.some((p) => kind(p) === v)),
      ),
    ].sort();
    if (!files.length && !shared.length) continue;
    const id = other.data.request_id;
    items.push({
      id,
      key: other.data.key,
      title: other.title,
      status: other.data.status,
      planVersion: otherPlan.data.version,
      files: files.slice(0, 20),
      filesCount: files.length,
      shared,
      dependsOn: reaches(requestId, id) ? "other" : reaches(id, requestId) ? "this" : null,
    });
  }
  return { planVersion: plan.data.version, items };
}
