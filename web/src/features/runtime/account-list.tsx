"use client";
import { useEffect, useRef, useState } from "react";
import { useWritable } from "@/components/async-state";
import { en as formEn, vi as formVi } from "./form-messages";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Switch } from "@/components/ui/switch";
import { AccountCard } from "./account-card";
import { AccountManage } from "./account-manage";
import { AccountModelAdd } from "./account-model-add";
import { useLocale } from "@/lib/i18n/provider";
import { useStudio } from "@/lib/studio-provider";
import type { AccountCli, AccountsView, AccountResult, DraftView } from "@/lib/accounts";
import type { RuntimeView } from "@/lib/studio-client";
import type { components } from "@/generated/api";
import { affectedRows } from "@/features/assignments/affected";
import type { AssignmentRow } from "@/lib/assignments";
import { AccountOff } from "./account-off";
import { AccountRemove } from "./account-remove";
import { en, vi } from "./account-messages";

type Account = components["schemas"]["ManagedAccountView"];
// Claude CLI chưa có lệnh liệt kê model, nên app gợi ý sẵn vài tên.
const claudeModels = ["claude-haiku-5-5", "claude-sonnet-5-6", "claude-opus-5-6"];
type Props = {
  accounts: AccountsView;
  runtime: RuntimeView;
  onReload(): void;
  onReconnect(account: Account, cli: AccountCli): void;
};
export function AccountList({ accounts, runtime, onReload, onReconnect }: Props) {
  const { locale } = useLocale();
  const { client } = useStudio();
  const writable = useWritable() && runtime.slots.inUse !== null;
  const m = locale === "vi" ? vi : en;
  const [busy, setBusy] = useState<string[]>([]);
  const [messages, setMessages] = useState<
    Record<string, { text: string; silent?: boolean; retry?: () => void }>
  >({});
  function show(id: string, text: string, silent = false, retry?: () => void) {
    setMessages((old) => ({ ...old, [id]: { text, silent, retry } }));
  }
  function actionMessage(id: string) {
    const item = messages[id];
    return (
      item && (
        <div role={item.silent ? undefined : "status"}>
          {item.text}
          {item.retry && <Button onClick={item.retry}>{m.retry}</Button>}
        </div>
      )
    );
  }
  const [expanded, setExpanded] = useState<string[]>([]);
  const [remove, setRemove] = useState<Account | null>(null);
  const [managing, setManaging] = useState<string | null>(null);
  const [adding, setAdding] = useState<string | null>(null);
  const [off, setOff] = useState<{ name: string; rows: AssignmentRow[]; go(): void } | null>(null);
  const alive = useRef(true);
  const timers = useRef<Set<ReturnType<typeof setTimeout>>>(new Set());
  useEffect(() => {
    alive.current = true;
    const pending = timers.current;
    return () => {
      alive.current = false;
      pending.forEach(clearTimeout);
      pending.clear();
    };
  }, []);
  const labels = locale === "vi" ? formVi : formEn;
  const explain = (code: string) =>
    code in labels ? labels[code as keyof typeof labels] : `${labels.unknown} ${code}`;
  function action<T>(
    id: string,
    call: (key: string) => Promise<AccountResult<T>>,
    done?: (value: T) => void | Promise<void>,
    key = crypto.randomUUID(),
  ) {
    if (!writable) return;
    setBusy((old) => [...old, id]);
    show(id, "");
    void call(key)
      .then(async (result) => {
        if (result.kind === "recorded") {
          await done?.(result.value);
          onReload();
        } else if (result.kind === "stale") {
          show(id, m.stale);
          onReload();
        } else if (result.kind === "refused") show(id, explain(result.code));
        else {
          show(id, m.pending, false, () => action(id, call, done, key));
        }
      })
      .catch((error: unknown) => {
        // Khung app đã đọc to lỗi mất kết nối. Nút thử lại dùng đúng khóa cũ nên không chạy hai lần.
        show(id, m.error, error instanceof Error && error.message === "response_lost", () =>
          action(id, call, done, key),
        );
      })
      .finally(() => setBusy((old) => old.filter((x) => x !== id)));
  }
  /** Theo một việc kiểm tới khi xong. `job` là model vừa bật, "list" là lấy danh sách. */
  async function poll(id: string, draft: string | DraftView, job: "check" | "list" | { model: string }) {
    if (!client) return;
    let current = typeof draft === "string" ? null : draft;
    const draftId = typeof draft === "string" ? draft : draft.id;
    let wait = current !== null;
    while (alive.current && (!current || ["pending", "checking"].includes(current.state))) {
      if (wait)
        await new Promise<void>((resolve) => {
          const timer = setTimeout(() => {
            timers.current.delete(timer);
            resolve();
          }, 2000);
          timers.current.add(timer);
        });
      wait = true;
      if (!alive.current) return;
      try {
        current = await client.accountDraft(draftId);
      } catch {
        if (alive.current) show(id, m.error);
      }
    }
    if (!alive.current || !current) return;
    const ok = current.state === "checked" && current.resultCode === "ok";
    const failure = current.resultCode ? explain(current.resultCode) : m.none;
    show(
      id,
      job === "check"
        ? ok
          ? m.checkedOk
          : `${m.checkedFail} ${failure}`
        : job === "list"
          ? ok
            ? m.gotList
            : `${m.listFail} ${failure}`
          : ok
            ? m.allowOk(job.model)
            : `${m.allowFail(job.model)} ${failure}`,
    );
    if (job === "check" && current.result?.models.length) {
      const details = current.result.models
        .map(
          (item) =>
            `${item.model}: ${item.status === "available" ? labels.modelOn : item.status === "not_allowed" ? labels.modelFailed : labels.notRun}`,
        )
        .join(" · ");
      show(id, `${ok ? m.checkedOk : `${m.checkedFail} ${failure}`} ${details}`);
    }
    onReload();
  }
  function check(account: Account, cli: AccountCli) {
    const kind = account.kind;
    if (!client || !kind || kind === "setup_token") return;
    action(
      account.id,
      (key) =>
        client.createAccountDraft(
          {
            accountId: account.id,
            provider: cli === "claude" ? "anthropic" : "openai",
            kind,
            label: account.label,
            customOrigin: account.customOrigin,
            apiPath: account.apiPath,
            authStyle:
              account.authStyle === "bearer" || account.authStyle === "x_api_key" ? account.authStyle : null,
            models: [],
            purpose: "check",
          },
          key,
        ),
      (draft) => poll(account.id, draft, "check"),
    );
  }
  function allow(account: Account, model: string, allowed: boolean) {
    if (!client) return;
    action(
      account.id,
      (key) =>
        client.allowModel(
          { id: account.id, revision: account.revision, etag: account.etag, model, allowed },
          key,
        ),
      (value) => {
        if (value.draftId) return poll(account.id, value.draftId, { model });
        show(account.id, allowed ? m.allowOk(model) : m.allowOff(model));
      },
    );
  }
  /** Tắt thứ đang được phân công thì hỏi lại; không đọc được phân công thì vẫn cho tắt. */
  function turnOff(account: Account, name: string, go: () => void, model?: string) {
    if (!client) return;
    setBusy((old) => [...old, account.id]);
    void client
      .assignments()
      .then(
        (view) => affectedRows(view, account.id, model),
        () => [],
      )
      .then((rows) => {
        setBusy((old) => old.filter((x) => x !== account.id));
        if (!alive.current) return;
        if (rows.length) setOff({ name, rows, go });
        else go();
      });
  }
  if (!client) return null;
  const everyone = accounts.clis.flatMap((group) => group.accounts.map((account) => ({ account, group })));
  const managed = everyone.find(({ account }) => account.id === managing);
  const naming = everyone.find(({ account }) => account.id === adding);
  const open = (id: string) => setExpanded((old) => (old.includes(id) ? old : [...old, id]));
  return (
    <div className="space-y-4">
      <Card className="flex flex-wrap items-center justify-between gap-4 p-5">
        <div className="min-w-0 flex-1 basis-64">
          <h2 className="font-semibold">{m.switchTitle}</h2>
          <p className="text-sm text-muted-foreground">{m.switchNote}</p>
        </div>
        <div className="flex flex-wrap gap-5">
          {accounts.clis.map((group) => {
            const name = group.cli === "claude" ? "Claude" : "Codex";
            return (
              <Switch
                key={group.cli}
                checked={group.autoSwitch}
                aria-label={`${m.switchTitle}: ${name}`}
                disabled={!writable || busy.includes(group.cli)}
                onClick={() =>
                  action(group.cli, (key) =>
                    client.setAutoSwitch(
                      {
                        cli: group.cli,
                        revision: group.revision,
                        etag: group.etag,
                        autoSwitch: !group.autoSwitch,
                      },
                      key,
                    ),
                  )
                }
              >
                {name}
              </Switch>
            );
          })}
        </div>
        {accounts.clis.map((group) => (
          <div key={group.cli} className="w-full empty:hidden">
            {actionMessage(group.cli)}
          </div>
        ))}
      </Card>
      <ul className="grid items-start gap-4 lg:grid-cols-2">
        {accounts.clis.flatMap((group) =>
          group.accounts.map((account, i) => (
            <li key={account.id} className="min-w-0">
              <AccountCard
                account={account}
                cli={group.cli}
                order={group.accounts.length > 1 ? i + 1 : null}
                cliReady={runtime.profiles.some((p) => p.cli === group.cli && p.status === "enabled")}
                quotaBack={!!account.quotaResetAt && Date.parse(account.quotaResetAt) <= Date.now()}
                locked={!writable || busy.includes(account.id)}
                expanded={expanded.includes(account.id)}
                message={actionMessage(account.id)}
                explain={explain}
                onToggle={() =>
                  setExpanded((old) =>
                    old.includes(account.id) ? old.filter((id) => id !== account.id) : [...old, account.id],
                  )
                }
                onReconnect={() => onReconnect(account, group.cli)}
                onCheck={() => check(account, group.cli)}
                onList={() => {
                  open(account.id);
                  action(
                    account.id,
                    (key) =>
                      client.refreshModels(
                        { id: account.id, revision: account.revision, etag: account.etag },
                        key,
                      ),
                    (draft) => poll(account.id, draft, "list"),
                  );
                }}
                onAllow={(model, allowed) =>
                  allowed
                    ? allow(account, model, true)
                    : turnOff(account, model, () => allow(account, model, false), model)
                }
                onAddModel={() => setAdding(account.id)}
                onManage={() => setManaging(account.id)}
              />
            </li>
          )),
        )}
      </ul>
      {managed && (
        <AccountManage
          account={managed.account}
          first={managed.group.accounts[0]?.id === managed.account.id}
          locked={!writable || busy.includes(managed.account.id) || managed.account.kind === "setup_token"}
          onClose={() => setManaging(null)}
          onParallel={(maxParallel) => {
            const { id, revision, etag } = managed.account;
            setManaging(null);
            action(id, (key) => client.setAccountParallel({ id, revision, etag, maxParallel }, key));
          }}
          onFirst={() => {
            const { account, group } = managed;
            setManaging(null);
            action(account.id, (key) =>
              client.orderAccounts(
                {
                  cli: group.cli,
                  order: [
                    account,
                    ...group.accounts.filter((a) => a.id !== account.id && a.kind !== "setup_token"),
                  ].map((a) => ({ id: a.id, revision: a.revision })),
                },
                key,
              ),
            );
          }}
          onEnabled={() => {
            const { account } = managed;
            const { id, revision, etag, enabled } = account;
            setManaging(null);
            const go = () =>
              action(id, (key) => client.setAccountEnabled({ id, revision, etag, enabled: !enabled }, key));
            if (enabled) turnOff(account, account.label, go);
            else go();
          }}
          onRemove={() => {
            setManaging(null);
            setRemove(managed.account);
          }}
        />
      )}
      {naming && (
        <AccountModelAdd
          label={naming.account.label}
          suggestions={[
            ...new Set([
              ...(naming.group.cli === "claude" ? claudeModels : []),
              ...naming.group.accounts.flatMap((a) => a.models.map((model) => model.model)),
            ]),
          ].filter((model) => !naming.account.models.some((x) => x.model === model && x.allowed))}
          onClose={() => setAdding(null)}
          onAdd={(model) => {
            setAdding(null);
            open(naming.account.id);
            allow(naming.account, model, true);
          }}
        />
      )}
      {off && (
        <AccountOff
          name={off.name}
          rows={off.rows}
          onClose={() => setOff(null)}
          onConfirm={() => {
            setOff(null);
            off.go();
          }}
        />
      )}
      {remove && (
        <AccountRemove
          label={remove.label}
          busy={!writable || busy.includes(remove.id)}
          last={
            !accounts.clis
              .flatMap((g) => g.accounts)
              .some(
                (a) =>
                  a.id !== remove.id &&
                  a.state === "active" &&
                  accounts.clis.find((g) => g.accounts.some((x) => x.id === remove.id))?.accounts.includes(a),
              )
          }
          onClose={() => {
            setRemove(null);
          }}
          onConfirm={() => {
            setRemove(null);
            action(remove.id, (key) =>
              client.removeAccount({ id: remove.id, revision: remove.revision, etag: remove.etag }, key),
            );
          }}
        />
      )}
    </div>
  );
}
