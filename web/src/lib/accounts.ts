import type { components } from "../generated/api";
export type AccountsView = components["schemas"]["AccountsView"];
export type DraftView = components["schemas"]["DraftView"];
export type AccountDraftBody = components["schemas"]["AccountDraftBody"];
export type SigninView = components["schemas"]["SigninView"];
export type AccountCli = components["schemas"]["CliView"]["cli"];
export type AccountResult<T> =
  | { kind: "recorded"; value: T }
  | { kind: "pending" }
  | { kind: "stale" }
  | { kind: "refused"; code: string };
export interface AccountsClient {
  accounts(): Promise<AccountsView>;
  accountDraft(id: string): Promise<DraftView>;
  createAccountDraft(input: AccountDraftBody, key: string): Promise<AccountResult<DraftView>>;
  saveAccountDraft(
    input: { id: string; revision: number; fingerprint: string },
    key: string,
  ): Promise<AccountResult<{ intentId: string }>>;
  cancelAccountDraft(
    input: { id: string; revision: number },
    key: string,
  ): Promise<AccountResult<{ revision: number }>>;
  orderAccounts(
    input: { cli: AccountCli; order: { id: string; revision: number }[] },
    key: string,
  ): Promise<AccountResult<{ cli: string }>>;
  refreshModels(
    input: {
      id: string;
      revision: number;
      etag: string;
    },
    key: string,
  ): Promise<AccountResult<DraftView>>;
  /** Bật một model chưa kiểm thì app gọi thử trước; `draftId` là việc kiểm đó. */
  allowModel(
    input: { id: string; revision: number; etag: string; model: string; allowed: boolean },
    key: string,
  ): Promise<AccountResult<{ revision: number; draftId?: string }>>;
  setAccountParallel(
    input: { id: string; revision: number; etag: string; maxParallel: number },
    key: string,
  ): Promise<AccountResult<{ revision: number }>>;
  setAccountEnabled(
    input: { id: string; revision: number; etag: string; enabled: boolean },
    key: string,
  ): Promise<AccountResult<{ revision: number }>>;
  setAutoSwitch(
    input: { cli: AccountCli; revision: number; etag: string; autoSwitch: boolean },
    key: string,
  ): Promise<AccountResult<{ revision: number }>>;
  removeAccount(
    input: { id: string; revision: number; etag: string },
    key: string,
  ): Promise<AccountResult<{ revision: number }>>;
  currentSignin(): Promise<SigninView | null>;
  signin(id: string): Promise<SigninView>;
  startSignin(
    input: { cli: AccountCli; label: string; accountId?: string; method?: "device" | "browser" | "paste" },
    key: string,
  ): Promise<AccountResult<SigninView>>;
  sendSigninCode(
    input: { id: string; revision: number; etag: string; code: string },
    key: string,
  ): Promise<AccountResult<SigninView>>;
  cancelSignin(
    input: { id: string; revision: number; etag: string },
    key: string,
  ): Promise<AccountResult<SigninView>>;
  tryNow(
    input: { projectId: string; requestId: string },
    key: string,
  ): Promise<AccountResult<{ result: "woken" }>>;
}
