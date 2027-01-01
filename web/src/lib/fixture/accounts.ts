import type { AccountsClient, AccountsView, AccountResult, DraftView, SigninView } from "../accounts";
import { load, type Storage } from "./storage";

type State = {
  view: AccountsView;
  drafts: DraftView[];
  session: SigninView | null;
  previousStates: Record<string, AccountsView["clis"][number]["accounts"][number]["state"]>;
  closedSessions: SigninView[];
  serial: number;
  modelRevisions?: Record<string, number>;
};
const key = "aegisflow-fixture-accounts";
const stamp = () => new Date().toISOString();
const tag = (id: string, revision: number) => `"${id}:${revision}"`;
const recorded = <T>(value: T): AccountResult<T> => ({ kind: "recorded", value });
const stale = { kind: "stale" } as const;
const missing = { kind: "refused", code: "missing" } as const;
function seed(): State {
  const account = (
    id: string,
    label: string,
    kind: "claude_login" | "chatgpt",
    quota: boolean,
    haiku = false,
  ) => ({
    id,
    label,
    kind,
    customOrigin: null,
    apiPath: null,
    authStyle: null,

    enabled: true,
    position: id === "claude-2" ? 1 : 0,
    revision: 1,
    etag: tag(id, 1),
    busy: false,
    maxParallel: 2,
    runningCount: 0,
    state: quota ? ("quota" as const) : ("active" as const),
    needsSigninCode: null,
    quotaResetAt: quota ? "2030-01-01T01:00:00Z" : null,
    nextTryAt: quota ? "2030-01-01T01:01:00Z" : null,
    rateLimitedUntil: null,
    createdAt: "2026-01-01T00:00:00Z",
    lastRunAt: null,
    modelJob: null,
    models: [
      {
        model: "sample-cheap",
        status: "available",
        allowed: true,
        reasonCode: null,
        source: "check",
        checkedAt: "2026-01-01T00:00:00Z",
      },
      {
        model: "sample-strong",
        status: quota ? "not_allowed" : "available",
        allowed: !quota,
        reasonCode: null,
        source: "check",
        checkedAt: "2026-01-01T00:00:00Z",
      },
      ...(haiku
        ? [
            {
              model: "claude-haiku-4",
              status: "available" as const,
              allowed: true,
              reasonCode: null,
              source: "check" as const,
              checkedAt: "2026-01-01T00:00:00Z",
            },
          ]
        : []),
    ],
  });
  return {
    view: {
      boxReady: true,
      claudePasteEnabled: true,
      clis: [
        {
          cli: "claude",
          autoSwitch: true,
          revision: 1,
          etag: tag("claude", 1),
          accounts: [
            account("claude-1", "Claude", "claude_login", false, true),
            account("claude-2", "Claude quota", "claude_login", true),
          ],
        },
        {
          cli: "codex",
          autoSwitch: true,
          revision: 1,
          etag: tag("codex", 1),
          accounts: [account("codex-1", "Codex", "chatgpt", false)],
        },
      ],
    },
    drafts: [],
    session: null,
    previousStates: {},
    closedSessions: [],
    serial: 1,
  };
}

export function accountsFixture(options: { storage: Storage; online(): boolean }): AccountsClient {
  function read(): State {
    try {
      const raw = options.storage.getItem(key);
      if (raw) return JSON.parse(raw);
    } catch {}
    return seed();
  }
  function write(state: State) {
    options.storage.setItem(key, JSON.stringify(state));
  }
  const offline = () => !options.online();
  const refused = { kind: "refused", code: "offline" } as const;
  const add = (
    s: State,
    cli: "claude" | "codex",
    label: string,
    kind: DraftView["form"]["kind"],
    form?: DraftView["form"],
  ) => {
    const group = s.view.clis.find((v) => v.cli === cli)!;
    const id = `sample-${++s.serial}`;
    group.accounts.push({
      id,
      label,
      kind,
      customOrigin: form?.customOrigin ?? null,
      apiPath: form?.apiPath ?? null,
      authStyle: form?.authStyle ?? null,

      enabled: true,
      position: group.accounts.length,
      revision: 1,
      etag: tag(id, 1),
      busy: false,
      maxParallel: 2,
      runningCount: 0,
      state: "active",
      needsSigninCode: null,
      quotaResetAt: null,
      nextTryAt: null,
      rateLimitedUntil: null,
      createdAt: stamp(),
      lastRunAt: null,
      modelJob: null,
      models: form ? modelEvidence(form) : [],
    });
    return id;
  };
  const modelEvidence = (form: DraftView["form"]) =>
    (form.models?.length ? form.models : ["sample-cheap", "sample-strong"]).map((model) => ({
      model,
      status: "available",
      allowed: true,
      reasonCode: null,
      source: "check",
      checkedAt: stamp(),
    }));
  const bump = (v: SigninView) => {
    v.revision++;
    v.etag = tag(v.id, v.revision);
  };
  const open = (v: SigninView) => ["starting", "waiting", "checking"].includes(v.state);
  const advance = (s: State): SigninView | null => {
    const v = s.session;
    if (!v) return null;
    if (v.state === "starting") {
      v.state = "waiting";
      v.link =
        v.cli === "claude"
          ? v.method === "browser"
            ? "https://claude.com/cai/oauth/authorize?redirect_uri=http%3A%2F%2Flocalhost%3A1234%2Fcallback"
            : "https://claude.ai/oauth/authorize?redirect_uri=https%3A%2F%2Fplatform.claude.com%2Foauth%2Fcode%2Fcallback"
          : "https://auth.openai.com/codex/device";
      v.codeRequested = v.cli === "claude" && v.method !== "browser";
      v.deviceCode = v.cli === "codex" && v.method === "device" ? "ABCD-12345" : null;
      v.resultCode = v.codeRequested ? "paste_code" : null;
      bump(v);
    } else if (v.state === "checking") {
      v.state = "signed_in";
      const known = s.view.clis.flatMap((g) => g.accounts).find((a) => a.id === v.accountId);
      if (known) {
        known.state = known.enabled ? "active" : "off";
        known.needsSigninCode = null;
        known.revision++;
        known.etag = tag(known.id, known.revision);
        s.previousStates[known.id] = "active";
      } else v.accountId = add(s, v.cli, v.label, v.cli === "claude" ? "claude_login" : "chatgpt");
      v.resultCode = "ok";
      v.link = null;
      v.deviceCode = null;
      v.codeRequested = false;
      bump(v);
    } else if (v.state === "waiting" && (v.cli === "codex" || v.method === "browser")) {
      v.state = "checking";
      bump(v);
    }
    write(s);
    return v;
  };
  const client: AccountsClient = {
    async accounts() {
      const state = read();
      return {
        ...state.view,
        clis: state.view.clis.map((cli) => ({
          ...cli,
          accounts: cli.accounts.map((account) => {
            const job = state.drafts.find(
              (draft) =>
                draft.accountId === account.id &&
                (draft.purpose === "models" || draft.purpose === "check") &&
                (draft.state === "pending" || draft.state === "checking"),
            );
            return {
              ...account,
              modelJob: job
                ? {
                    kind: job.purpose === "models" ? ("list" as const) : ("check" as const),
                    state: job.state as "pending" | "checking",
                  }
                : null,
            };
          }),
        })),
      };
    },
    async accountDraft(id) {
      const s = read(),
        d = s.drafts.find((v) => v.id === id);
      if (!d) throw new Error("missing");
      if (d.saveState === "saving") {
        d.saveState = "saved";
        d.revision++;
      }
      if (d.state === "pending") {
        d.state = "checking";
        d.revision++;
      } else if (d.state === "checking") {
        d.state = "checked";
        d.revision++;
        const accountForCheck = s.view.clis.flatMap((g) => g.accounts).find((a) => a.id === d.accountId);
        let automatic = ["sample-cheap", "sample-strong"];
        try {
          const saved = JSON.parse(options.storage.getItem("aegisflow-fixture-assignments") ?? "{}");
          const cli = d.form.provider === "anthropic" ? "claude" : "codex";
          automatic = ["cheap", "strong"].map(
            (tier) => saved.automatic?.[`${cli}:${tier}`]?.model ?? `sample-${tier}`,
          );
        } catch {}
        const enabled = accountForCheck?.models.filter((m) => m.allowed).map((m) => m.model) ?? [];
        const chosen = accountForCheck?.models.length
          ? [...new Set([...automatic.filter((name) => enabled.includes(name)), ...enabled])].slice(0, 5)
          : d.form.models.length
            ? d.form.models
            : automatic;
        const results = chosen.map((model) => ({
          model,
          status: model === "sample-not-allowed" ? "not_allowed" : "available",
          checkedAt: stamp(),
        }));
        d.resultCode =
          d.form.label === "Bad key"
            ? "key"
            : d.form.label === "No model"
              ? "model_missing"
              : d.form.label === "Out of quota"
                ? "quota"
                : results.some((m) => m.status === "available")
                  ? "ok"
                  : "model_missing";
        if (d.purpose === "models") {
          d.resultCode = "ok";
          const account = s.view.clis.flatMap((g) => g.accounts).find((a) => a.id === d.accountId);
          if (!account || account.revision !== s.modelRevisions?.[d.id]) d.resultCode = "account_changed";
          else if (account.kind === "claude_login") d.resultCode = "list_unsupported";
        }
        if (d.resultCode !== "ok") d.state = "failed";
        d.result = {
          lines:
            d.purpose === "models"
              ? [d.resultCode]
              : [
                  "address",
                  ...(d.resultCode === "key" ? [] : ["key"]),
                  ...(d.resultCode === "ok" ? ["models"] : []),
                  d.resultCode,
                ],
          models: d.purpose === "models" ? [] : ["ok", "model_missing"].includes(d.resultCode) ? results : [],
        };
      }
      write(s);
      return d;
    },
    async createAccountDraft(input) {
      if (offline()) return refused;
      const s = read();
      const { credential, accountId, purpose, ...form } = input;
      if (form.models.length > 5) return { kind: "refused", code: "form_invalid" };
      void credential;
      if (
        accountId &&
        purpose === "check" &&
        s.drafts.some(
          (d) =>
            d.accountId === accountId &&
            (d.purpose === "check" || d.purpose === "models") &&
            (d.state === "pending" || d.state === "checking"),
        )
      )
        return { kind: "refused", code: "account_busy" };
      const id = `draft-${++s.serial}`;
      const d: DraftView = {
        id,
        accountId: accountId ?? null,
        purpose,
        form,
        state: "pending",
        revision: 1,
        fingerprint: id,
        resultCode: null,
        result: null,
        expiresAt: new Date(Date.now() + 600000).toISOString(),
        saveState: null,
        savedAccountId: null,
      };
      s.drafts.push(d);
      write(s);
      return recorded(d);
    },
    async saveAccountDraft(input) {
      if (offline()) return refused;
      const s = read(),
        d = s.drafts.find((v) => v.id === input.id);
      if (!d) return missing;
      if (d.revision !== input.revision || d.fingerprint !== input.fingerprint) return stale;
      if (d.state !== "checked" || d.resultCode !== "ok" || d.saveState !== null || d.purpose !== "save")
        return { kind: "refused", code: "check_invalid" };
      const account = s.view.clis.flatMap((g) => g.accounts).find((a) => a.id === d.accountId);
      if (d.accountId && !account) return missing;
      if (account) {
        Object.assign(account, {
          label: d.form.label,
          customOrigin: d.form.customOrigin ?? null,
          apiPath: d.form.apiPath ?? null,
          authStyle: d.form.authStyle ?? null,

          models: account.models.map((old) => {
            const evidence = d.result?.models.find((m) => m.model === old.model);
            return evidence
              ? { ...old, status: evidence.status, checkedAt: evidence.checkedAt ?? null, source: "check" }
              : old;
          }),
          quotaResetAt: null,
          nextTryAt: null,
          state: account.enabled ? "active" : "off",
        });
        s.previousStates[account.id] = "active";
        account.revision++;
        account.etag = tag(account.id, account.revision);
        d.savedAccountId = account.id;
      } else {
        d.savedAccountId = add(
          s,
          d.form.provider === "anthropic" ? "claude" : "codex",
          d.form.label,
          d.form.kind,
          d.form,
        );
        const created = s.view.clis.flatMap((g) => g.accounts).find((a) => a.id === d.savedAccountId)!;
        created.models = (d.result?.models ?? []).map((m) => ({
          ...m,
          checkedAt: m.checkedAt ?? null,
          allowed: m.status === "available",
          reasonCode: null,
          source: "check",
        }));
      }
      d.saveState = "saving";
      d.revision++;
      write(s);
      return recorded({ intentId: `intent-${d.id}` });
    },
    async cancelAccountDraft(input) {
      if (offline()) return refused;
      const s = read(),
        d = s.drafts.find((v) => v.id === input.id);
      if (!d) return missing;
      if (d.revision !== input.revision) return stale;
      if (d.state === "cancelled" || d.saveState !== null) return { kind: "refused", code: "draft_closed" };
      d.state = "cancelled";
      d.revision++;
      write(s);
      return recorded({ revision: d.revision });
    },
    async orderAccounts(input) {
      if (offline()) return refused;
      const s = read(),
        g = s.view.clis.find((v) => v.cli === input.cli)!;
      if (
        input.order.length !== g.accounts.length ||
        new Set(input.order.map((v) => v.id)).size !== g.accounts.length
      )
        return stale;
      for (const item of input.order) {
        const a = g.accounts.find((v) => v.id === item.id);
        if (!a) return stale;
        if (a.revision !== item.revision) return stale;
      }
      g.accounts.sort(
        (a, b) => input.order.findIndex((v) => v.id === a.id) - input.order.findIndex((v) => v.id === b.id),
      );
      g.accounts.forEach((a, i) => {
        a.position = i;
        a.revision++;
        a.etag = tag(a.id, a.revision);
      });
      write(s);
      return recorded({ cli: input.cli });
    },
    async refreshModels(input) {
      if (offline()) return refused;
      const s = read();
      const group = s.view.clis.find((g) => g.accounts.some((a) => a.id === input.id));
      const account = group?.accounts.find((a) => a.id === input.id);
      if (!account || !group || !account.kind || account.kind === "setup_token") return missing;
      if (account.revision !== input.revision || account.etag !== input.etag) return stale;
      if (
        s.drafts.some(
          (d) =>
            d.accountId === account.id &&
            (d.purpose === "models" || d.purpose === "check") &&
            (d.state === "pending" || d.state === "checking"),
        )
      )
        return { kind: "refused", code: "account_busy" };
      const id = `draft-${++s.serial}`;
      const d: DraftView = {
        id,
        accountId: account.id,
        purpose: "models",
        state: "pending",
        revision: 1,
        fingerprint: id,
        form: {
          provider: group.cli === "claude" ? "anthropic" : "openai",
          kind: account.kind,
          label: account.label,
          models: [],
          customOrigin: account.customOrigin,
          apiPath: account.apiPath,
          authStyle:
            account.authStyle === "bearer" || account.authStyle === "x_api_key" ? account.authStyle : null,
        },
        resultCode: null,
        result: null,
        expiresAt: new Date(Date.now() + 600000).toISOString(),
        saveState: null,
        savedAccountId: null,
      };
      s.drafts.push(d);
      (s.modelRevisions ??= {})[id] = account.revision;
      write(s);
      return recorded(d);
    },
    async allowModel(input) {
      if (offline()) return refused;
      const s = read();
      const group = s.view.clis.find((g) => g.accounts.some((a) => a.id === input.id));
      const account = group?.accounts.find((a) => a.id === input.id);
      if (!group || !account || !account.kind || account.kind === "setup_token") return missing;
      if (account.revision !== input.revision || account.etag !== input.etag) return stale;
      let model = account.models.find((m) => m.model === input.model);
      if (!input.allowed && !model) return { kind: "refused", code: "form_invalid" };
      const test = input.allowed && model?.status !== "available";
      if (!model) {
        model = {
          model: input.model,
          status: "not_checked",
          allowed: false,
          reasonCode: null,
          source: "check",
          checkedAt: null,
        };
        account.models.push(model);
      }
      const works = input.model !== "sample-not-allowed";
      if (test) {
        model.status = works ? "available" : "not_allowed";
        model.reasonCode = works ? null : "model_missing";
        model.checkedAt = stamp();
      }
      model.allowed = input.allowed && works;
      account.revision++;
      account.etag = tag(account.id, account.revision);
      if (!test) {
        write(s);
        return recorded({ revision: account.revision });
      }
      const draftId = `draft-${++s.serial}`;
      s.drafts.push({
        id: draftId,
        accountId: account.id,
        purpose: "models",
        state: works ? "checked" : "failed",
        revision: 2,
        fingerprint: draftId,
        form: {
          provider: group.cli === "claude" ? "anthropic" : "openai",
          kind: account.kind,
          label: account.label,
          models: [],
          customOrigin: account.customOrigin,
          apiPath: account.apiPath,
          authStyle: null,
        },
        resultCode: works ? "ok" : "model_missing",
        result: { lines: [], models: [] },
        expiresAt: new Date(Date.now() + 600000).toISOString(),
        saveState: null,
        savedAccountId: null,
      });
      write(s);
      return recorded({ revision: account.revision, draftId });
    },
    async setAccountParallel(input) {
      if (offline()) return refused;
      const s = read();
      const a = s.view.clis.flatMap((v) => v.accounts).find((v) => v.id === input.id);
      if (!a) return missing;
      if (a.revision !== input.revision || a.etag !== input.etag) return stale;
      if (!Number.isInteger(input.maxParallel) || input.maxParallel < 1 || input.maxParallel > 4)
        return { kind: "refused", code: "form_invalid" };
      a.maxParallel = input.maxParallel;
      a.revision++;
      a.etag = tag(a.id, a.revision);
      write(s);
      return recorded({ revision: a.revision });
    },
    async setAccountEnabled(input) {
      if (offline()) return refused;
      const s = read(),
        a = s.view.clis.flatMap((v) => v.accounts).find((v) => v.id === input.id);
      if (!a) return missing;
      if (a.revision !== input.revision || a.etag !== input.etag) return stale;
      if (!input.enabled && a.enabled) s.previousStates[a.id] = a.state;
      a.state = input.enabled
        ? (s.previousStates[a.id] ?? (a.quotaResetAt || a.nextTryAt ? "quota" : "active"))
        : "off";
      a.enabled = input.enabled;
      a.revision++;
      a.etag = tag(a.id, a.revision);
      write(s);
      return recorded({ revision: a.revision });
    },
    async setAutoSwitch(input) {
      if (offline()) return refused;
      const s = read(),
        g = s.view.clis.find((v) => v.cli === input.cli)!;
      if (g.revision !== input.revision || g.etag !== input.etag) return stale;
      g.autoSwitch = input.autoSwitch;
      g.revision++;
      g.etag = tag(g.cli, g.revision);
      write(s);
      return recorded({ revision: g.revision });
    },
    async removeAccount(input) {
      if (offline()) return refused;
      const s = read(),
        g = s.view.clis.find((v) => v.accounts.some((a) => a.id === input.id)),
        a = g?.accounts.find((v) => v.id === input.id);
      if (!g || !a) return missing;
      if (a.revision !== input.revision || a.etag !== input.etag) return stale;
      g.accounts = g.accounts.filter((v) => v.id !== input.id);
      write(s);
      return recorded({ revision: a.revision + 1 });
    },
    async currentSignin() {
      const s = read();
      return s.session && open(s.session) ? advance(s) : null;
    },
    async signin(id) {
      const s = read();
      if (s.session?.id !== id) {
        const closed = s.closedSessions.find((v) => v.id === id);
        if (!closed) throw new Error("missing");
        return closed;
      }
      return advance(s)!;
    },
    async startSignin(input) {
      if (offline()) return refused;
      const s = read(),
        id = `signin-${++s.serial}`,
        now = Date.now();
      if (input.cli === "codex" && input.method === "paste")
        return { kind: "refused", code: "method_invalid" };
      if (input.cli === "claude" && input.method === "paste" && s.view.claudePasteEnabled === false)
        return { kind: "refused", code: "method_off" };
      if (s.session && open(s.session)) return { kind: "refused", code: "signin_busy" };
      if (s.session) s.closedSessions.push(s.session);
      s.session = {
        id,
        cli: input.cli,
        method: input.method ?? (input.cli === "claude" ? "browser" : "device"),
        label: input.label,
        accountId: input.accountId ?? null,
        state: "starting",
        resultCode: null,
        link: null,
        deviceCode: null,
        codeRequested: false,
        revision: 1,
        etag: tag(id, 1),
        createdAt: new Date(now).toISOString(),
        expiresAt: new Date(now + (input.cli === "claude" ? 600000 : 900000)).toISOString(),
      };
      write(s);
      return recorded(s.session);
    },
    async sendSigninCode(input) {
      if (offline()) return refused;
      const s = read(),
        v = s.session;
      if (!v || v.id !== input.id) return missing;
      if (v.revision !== input.revision || v.etag !== input.etag) return stale;
      if (v.state !== "waiting" || v.cli !== "claude" || v.method === "browser")
        return { kind: "refused", code: "code_not_requested" };
      if (input.code === "wrong") {
        v.resultCode = "code_rejected";
      } else {
        v.state = "checking";
        v.codeRequested = false;
        v.resultCode = null;
      }
      v.revision++;
      v.etag = tag(v.id, v.revision);
      write(s);
      return recorded(v);
    },
    async cancelSignin(input) {
      if (offline()) return refused;
      const s = read(),
        v = s.session;
      if (!v || v.id !== input.id) return missing;
      if (v.revision !== input.revision || v.etag !== input.etag) return stale;
      if (!open(v)) return { kind: "refused", code: "signin_closed" };
      v.state = "cancelled";
      v.resultCode = "cancelled";
      v.link = null;
      v.deviceCode = null;
      v.codeRequested = false;
      v.revision++;
      v.etag = tag(v.id, v.revision);
      write(s);
      return recorded(v);
    },
    async tryNow(input) {
      if (offline()) return refused;
      const project = load(options.storage).data.projects.find((p) => p.projectId === input.projectId);
      const request = project?.requests.find((r) => r.data.request_id === input.requestId);
      if (!request) return missing;
      return request.quotaWait ? recorded({ result: "woken" }) : { kind: "refused", code: "not_waiting" };
    },
  };
  const commands = [
    "createAccountDraft",
    "saveAccountDraft",
    "cancelAccountDraft",
    "orderAccounts",
    "refreshModels",
    "setAccountEnabled",
    "setAccountParallel",
    "setAutoSwitch",
    "removeAccount",
    "startSignin",
    "sendSigninCode",
    "cancelSignin",
    "tryNow",
  ] as const;
  const historyKey = `${key}-commands`;
  for (const name of commands) {
    const original = client[name] as (input: never, id: string) => Promise<AccountResult<unknown>>;
    const wrapped = async (input: Record<string, unknown>, id: string) => {
      if (offline()) return refused;
      const { credential, code, ...safe } = input;
      void credential;
      void code;
      const fingerprint = JSON.stringify([name, safe]);
      const history: Record<string, { fingerprint: string; result: AccountResult<unknown> }> = JSON.parse(
        options.storage.getItem(historyKey) ?? "{}",
      );
      const previous = history[id];
      if (previous)
        return previous.fingerprint === fingerprint
          ? previous.result
          : { kind: "refused" as const, code: "idempotency_conflict" };
      const result = await original(input as never, id);
      history[id] = { fingerprint, result };
      options.storage.setItem(historyKey, JSON.stringify(history));
      return result;
    };
    Object.assign(client, { [name]: wrapped });
  }
  return client;
}
