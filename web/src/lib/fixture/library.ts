import type { components } from "../../generated/api";
import type { LibraryClient, LibraryResult } from "../library";
import type { OutsideChange, OutsidePackage } from "../library-outside";
import { canonical, etag } from "./state";
import { load as loadStudio, type Storage } from "./storage";
import {
  defaultLibraryStages,
  librarySeed,
  outsideSeed,
  visible,
  releaseTag,
  releaseValue,
  type FixtureLibraryState,
} from "./library-data";

type Schema = components["schemas"];
type Options = {
  storage: Storage;
  policy?: () => Promise<Schema["LibraryPolicyView"]>;
  owner: boolean;
  projects?: { projectId: string; projectName: string }[];
  unavailable(): boolean;
  canRead(projectId: string): boolean;
  clock(): string;
  locks: { request<T>(name: string, callback: () => Promise<T>): Promise<T> } | null;
};
const key = "aegisflow-fixture-library";
function fresh(): FixtureLibraryState {
  return structuredClone(librarySeed);
}
function load(storage: Storage): FixtureLibraryState {
  try {
    const value = JSON.parse(storage.getItem(key) ?? "null");
    if (Array.isArray(value?.releases) && value?.commands && value?.bindings && value?.decisions)
      return value;
  } catch {
    /* Tạo lại dữ liệu mẫu hỏng. */
  }
  return fresh();
}
export function currentFixtureReleases(storage: Storage) {
  const state = load(storage);
  return state.releases.map((release) => {
    const detail = visible(state, release);
    return {
      digest: detail.digest,
      version: detail.version,
      state: detail.state,
      stacks: detail.stacks.map((s) => s.id),
      reason: detail.items.some((i) => i.state === "revoked_rights")
        ? "rights"
        : detail.items.some((i) => i.state === "revoked_outdated")
          ? "outdated"
          : null,
    };
  });
}
export function libraryFixture(options: Options): LibraryClient {
  const fail = () =>
    options.owner
      ? options.unavailable()
        ? ({ kind: "unavailable", code: "library_unavailable" } as const)
        : null
      : // Như server: người không phải chủ thì không biết thư viện có tồn tại.
        ({ kind: "not_found" } as const);
  async function command<T>(
    operation: string,
    commandKey: string,
    body: object,
    apply: (state: FixtureLibraryState) => LibraryResult<T>,
  ): Promise<LibraryResult<T>> {
    const unavailable = fail();
    if (unavailable) return unavailable;
    if (!/^[A-Za-z0-9_-]{1,100}$/.test(commandKey))
      return { kind: "refused", code: "invalid_idempotency_key" };
    const execute = async () => {
      const state = load(options.storage);
      const fingerprint = canonical([operation, body]);
      const previous = state.commands[commandKey];
      if (previous)
        return previous.fingerprint === fingerprint
          ? JSON.parse(JSON.stringify(previous.result))
          : ({ kind: "refused", code: "idempotency_conflict" } as const);
      const result = apply(state);
      if (result.kind === "done") {
        state.commands[commandKey] = { fingerprint, result };
        options.storage.setItem(key, JSON.stringify(state));
      }
      return result;
    };
    if (!options.locks) throw new Error("locks_unavailable");
    return options.locks.request(key, execute);
  }
  const outsideRows = (state: FixtureLibraryState): OutsidePackage[] =>
    [
      ...outsideSeed,
      ...loadStudio(options.storage)
        .data.projects.filter((s) => options.canRead(s.projectId))
        .flatMap((s) =>
          s.requests.flatMap((r): Omit<OutsidePackage, "etag">[] => {
            const choice = r.outsideStackChoice;
            if (!choice || choice.choice !== "continue" || r.plans.at(-1)?.data.digest !== choice.digest)
              return [];
            return choice.stacks.map((stack) => ({
              ecosystem: "stack",
              name: `${stack.name} ${stack.version}`,
              purpose: stack.reason,
              firstAt: r.updatedAt,
              uses: [
                {
                  projectId: s.projectId,
                  projectName: s.projectName,
                  requestId: r.data.request_id,
                  requestKey: r.data.key,
                },
              ],
              usesTotal: 1,
              projects: [{ projectId: s.projectId, projectName: s.projectName }],
              state: "open",
              reason: null,
              revision: 0,
            }));
          }),
        ),
    ].map((row) => {
      const now = { ...row, ...state.outside?.[`${row.ecosystem}:${row.name}`] };
      return { ...now, etag: etag(`${row.ecosystem}:${row.name}`, now.revision) };
    });
  const changeOutside = (
    operation: "set_aside" | "open",
    { key: commandKey, reason = null, ...body }: OutsideChange & { reason?: string | null },
  ) =>
    command<{ revision: number }>(`outside:${operation}`, commandKey, { ...body, reason }, (state) => {
      const row = outsideRows(state).find((r) => r.ecosystem === body.ecosystem && r.name === body.name);
      if (!row) return { kind: "not_found" };
      if (row.revision !== body.revision || row.etag !== body.etag)
        return { kind: "stale", currentRevision: row.revision };
      if (
        row.state === operation ||
        row.state === "existing" ||
        (operation === "set_aside" && !reason?.trim())
      )
        return { kind: "refused", code: "invalid_request" };
      const revision = row.revision + 1;
      state.outside = {
        ...state.outside,
        [`${row.ecosystem}:${row.name}`]: { state: operation, reason: reason?.trim() ?? null, revision },
      };
      return { kind: "done", value: { revision } };
    });
  return {
    async libraryOutside() {
      const failure = fail();
      if (failure) return failure;
      const packages = outsideRows(load(options.storage));
      return {
        kind: "done",
        value: { packages, open: packages.filter((p) => p.state === "open").length, canChange: true },
      };
    },
    libraryOutsideSetAside: (input) => changeOutside("set_aside", input),
    libraryOutsideBringBack: (input) => changeOutside("open", input),
    async libraryUsage() {
      const stacks = new Map<string, Schema["LibraryUsageProject"][]>();
      const bindings = load(options.storage).bindings;
      for (const project of (options.projects ?? []).filter((p) => options.canRead(p.projectId))) {
        const scopes = bindings[project.projectId]?.binding?.scopes ?? [];
        for (const stackId of new Set(scopes.map((scope) => scope.stack_id))) {
          const paths = [
            ...new Set(scopes.filter((scope) => scope.stack_id === stackId).map((scope) => scope.path)),
          ].sort();
          const rows = stacks.get(stackId) ?? [];
          rows.push({ projectId: project.projectId, name: project.projectName, paths });
          stacks.set(stackId, rows);
        }
      }
      return {
        kind: "done",
        value: {
          items: [...stacks]
            .sort(([a], [b]) => a.localeCompare(b))
            .map(([stackId, rows]) => ({
              stackId,
              projects: rows.sort(
                (a, b) => a.name.localeCompare(b.name) || a.projectId.localeCompare(b.projectId),
              ),
            })),
        },
      };
    },
    async libraryReleases(cursor) {
      const failure = fail();
      if (failure) return failure;
      const state = load(options.storage);
      const start = cursor ? state.releases.findIndex((r) => r.detail.digest === cursor) + 1 : 0;
      if (cursor && !start) throw new Error("invalid_cursor");
      const slice = state.releases.slice(start, start + 50);
      const active = options.policy
        ? (await options.policy()).policy?.library_digest
        : librarySeed.releases[0].detail.digest;
      const items: Schema["LibraryReleaseView"][] = slice.map((r) => {
        const d = visible(state, r);
        return {
          digest: d.digest,
          version: d.version,
          state: d.state,
          revision: d.revision,
          counts: [...new Set(d.items.map((i) => i.kind))].map((kind) => ({
            kind,
            count: d.items.filter((i) => i.kind === kind).length,
          })),
          stacks: d.stacks.map((s) => s.id),
          revokedRights: d.items.filter((i) => i.state === "revoked_rights").length,
          revokedOutdated: d.items.filter((i) => i.state === "revoked_outdated").length,
          active: d.digest === active,
          createdAt: r.createdAt,
          approvedAt: r.approvedAt,
        };
      });
      return {
        kind: "done",
        value: {
          items,
          nextCursor: start + 50 < state.releases.length ? (slice.at(-1)?.detail.digest ?? null) : null,
        },
      };
    },
    async libraryRelease(digest) {
      const failure = fail();
      if (failure) return failure;
      const state = load(options.storage);
      const release = state.releases.find((r) => r.detail.digest === digest);
      if (!release) return { kind: "not_found" };
      const value = visible(state, release);
      return { kind: "done", value: { value, etag: releaseTag(value) } };
    },
    async libraryExport(digest) {
      const result = await this.libraryRelease(digest);
      if (result.kind !== "done") return result;
      const value = result.value.value;
      return {
        kind: "done",
        value: { ...value, items: value.items.filter((i) => i.state !== "revoked_rights") },
      };
    },
    async libraryPolicy() {
      const failure = fail();
      if (!failure && options.policy) return { kind: "done", value: await options.policy() };
      return (
        failure ?? {
          kind: "done",
          value: {
            policy: {
              library_digest: librarySeed.releases[0].detail.digest,
              stages: [],
              cases_stacks: [],
              case_passages: 3,
              case_tokens: 2000,
            },
            version: librarySeed.releases[0].detail.version,
            pilotPassed: false,
            defaultStages: structuredClone(defaultLibraryStages),
          },
        }
      );
    },
    async libraryInstalled() {
      const failure = fail();
      if (failure) return failure;
      const state = load(options.storage);
      const items = librarySeed.installedItems;
      return {
        kind: "done",
        value: {
          digest: librarySeed.installedDigest,
          counts: [...new Set(items.map((i) => i.kind))].map((kind) => ({
            kind,
            count: items.filter((i) => i.kind === kind).length,
          })),
          unproven: items.filter((i) => i.state === "unproven").map((i) => i.id),
          imported: state.releases.some((r) => r.detail.digest === librarySeed.installedDigest),
        },
      };
    },
    async projectLibrary(projectId) {
      const failure = fail();
      if (failure) return failure;
      const state = load(options.storage);
      const value = state.bindings[projectId];
      if (!options.canRead(projectId) || !value) return { kind: "not_found" };
      return { kind: "done", value: { value, etag: etag(projectId, value.binding?.revision ?? 0) } };
    },
    libraryImport({ key: commandKey, digest }) {
      return command<Schema["ReleaseRecorded"]["value"]>("import", commandKey, { digest }, (state) => {
        if (digest !== librarySeed.installedDigest) return { kind: "refused", code: "library_changed" };
        let release = state.releases.find((r) => r.detail.digest === digest);
        if (!release) {
          release = structuredClone(librarySeed.releases[2]);
          release.detail.digest = digest;
          release.detail.version = `r${Math.max(...state.releases.map((r) => Number(r.detail.version.slice(1)))) + 1}`;
          release.createdAt = options.clock();
          state.releases.unshift(release);
        }
        return { kind: "done", value: releaseValue(release) };
      });
    },
    libraryApprove({ key: commandKey, digest, etag: seenTag, revision }) {
      return command<Schema["ReleaseRecorded"]["value"]>(
        "approve",
        commandKey,
        { digest, etag: seenTag, revision },
        (state) => {
          const release = state.releases.find((r) => r.detail.digest === digest);
          if (!release) return { kind: "not_found" };
          const d = visible(state, release);
          if (revision !== d.revision || seenTag !== releaseTag(d))
            return { kind: "stale", currentRevision: d.revision };
          const revoked = d.items.filter((i) => i.state.startsWith("revoked_")).map((i) => i.id);
          if (revoked.length) return { kind: "refused", code: "library_revoked", ids: revoked };
          if (d.state !== "verified" && d.state !== "approved")
            return {
              kind: "refused",
              code: "not_verified",
              ids: d.items.filter((i) => i.state === "unproven").map((i) => i.id),
            };
          if (release.detail.state !== "approved") {
            release.detail.state = "approved";
            release.detail.revision++;
            release.approvedAt = options.clock();
          }
          return { kind: "done", value: releaseValue(release) };
        },
      );
    },
    libraryWithdraw({ key: commandKey, ...body }) {
      return command<Schema["RevocationRecorded"]["value"]>("withdraw", commandKey, body, (state) => {
        const old = state.decisions[body.sourceDigest];
        if ((old?.revision ?? null) !== body.revision)
          return { kind: "stale", currentRevision: old?.revision ?? null };
        if (old && (old.reason === "rights" || body.reason === "outdated"))
          return { kind: "refused", code: "revoked" };
        const allItems = state.releases.flatMap((r) => r.detail.items);
        if (
          !allItems.some((i) =>
            i.sources?.some((s) => s.digest === body.sourceDigest || s.parentDigest === body.sourceDigest),
          )
        )
          return { kind: "not_found" };
        const targets = new Set([body.sourceDigest]);
        if (body.reason === "rights") {
          let changed = true;
          while (changed) {
            changed = false;
            for (const item of allItems)
              for (const source of item.sources ?? [])
                if (
                  source.parentDigest &&
                  source.digest &&
                  targets.has(source.parentDigest) &&
                  !targets.has(source.digest)
                ) {
                  targets.add(source.digest);
                  changed = true;
                }
          }
        }
        const items = allItems.filter((i) =>
          i.sources?.some(
            (s) => (s.digest && targets.has(s.digest)) || (s.parentDigest && targets.has(s.parentDigest)),
          ),
        );
        const revision = (old?.revision ?? 0) + 1;
        for (const target of targets) {
          const previous = state.decisions[target];
          if (!previous || (previous.reason === "outdated" && body.reason === "rights"))
            state.decisions[target] = { revision: (previous?.revision ?? 0) + 1, reason: body.reason };
        }
        return {
          kind: "done",
          value: {
            source_digest: body.sourceDigest,
            reason: body.reason,
            revision,
            items: items.length,
            attempts: 0,
            copies: targets.size - 1,
          },
        };
      });
    },
    libraryConfirm({ key: commandKey, projectId, etag: seenTag, ...body }) {
      return command<Schema["BindingRecorded"]["value"]>(
        "confirm",
        commandKey,
        { projectId, etag: seenTag, ...body },
        (state) => {
          const view = state.bindings[projectId];
          if (!view || !options.canRead(projectId)) return { kind: "not_found" };
          for (const scope of body.scopes) {
            const stack = view.stacks.find((s) => s.id === scope.stack_id);
            if (!stack) return { kind: "refused", code: "unknown_stack", folder: scope.path };
            for (const [name, version] of Object.entries(scope.versions)) {
              const support = stack.supports[name];
              const exact = /^[0-9]+(?:\.[0-9]+){0,2}(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$/;
              const matches =
                exact.test(version) &&
                version.length <= 100 &&
                (/[-+]/.test(version) || /[-+]/.test(support ?? "")
                  ? version === support
                  : version === support || version.startsWith((support ?? "") + "."));
              if (support && !matches)
                return { kind: "refused", code: "unsupported_version", folder: scope.path };
              if (!support) return { kind: "refused", code: "invalid", folder: null };
            }
          }
          const revision = view.binding?.revision ?? 0;
          if (body.revision !== revision || seenTag !== etag(projectId, revision))
            return { kind: "stale", currentRevision: revision };
          const keys = body.scopes.map((s) => `${s.path}\0${s.stack_id}`);
          if (new Set(keys).size !== keys.length) return { kind: "refused", code: "invalid", folder: null };
          const versions = new Map<string, string>();
          for (const scope of body.scopes)
            for (const [name, version] of Object.entries(scope.versions)) {
              const key = `${scope.path}\0${name}`;
              if (versions.has(key) && versions.get(key) !== version)
                return { kind: "refused", code: "invalid", folder: null };
              versions.set(key, version);
            }
          const scopes = [...body.scopes].sort(
            (a, b) => a.path.localeCompare(b.path) || a.stack_id.localeCompare(b.stack_id),
          );
          if (!view.binding || canonical(scopes) !== canonical(view.binding.scopes))
            view.binding = {
              scopes,
              revision: revision + 1,
              confirmed_by: "owner",
              confirmed_at: options.clock(),
            };
          view.proposalDiffers =
            !!view.proposal &&
            canonical(
              view.proposal.entries.map(({ path, stack_id, versions }) => ({ path, stack_id, versions })),
            ) !== canonical(view.binding.scopes);
          return { kind: "done", value: view.binding };
        },
      );
    },
  };
}
