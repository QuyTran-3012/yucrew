import type { components } from "../generated/api";
import type { OutsideChange, OutsidePackagesView } from "./library-outside";

type Schema = components["schemas"];
type Key = { key: string };
type Revision = Key & { revision: number; etag: string };
export type LibraryUnavailableCode =
  | "library_unavailable"
  | "read_error"
  | "symlink"
  | "file_type"
  | "limit"
  | "invalid_utf8"
  | "cr_bytes"
  | "secret"
  | "digest_mismatch"
  | "invalid"
  | "missing"
  | "unknown_file"
  | "path_missing"
  | "duplicate_id"
  | "id_folder"
  | "requires"
  | "source_missing"
  | "receipt_missing"
  | "receipt_changed"
  | "receipt_invalid"
  | "receipt_failed"
  | "receipt_stale"
  | "library_revoked"
  | "unknown_stack"
  | "cases_not_proven"
  | "not_verified"
  | "stale";
type Failure =
  { kind: "unavailable"; code: LibraryUnavailableCode } | { kind: "not_allowed" } | { kind: "not_found" };
export type LibraryRead<T> = { kind: "done"; value: T } | Failure;
export type LibraryRefusal =
  | {
      code:
        | "library_changed"
        | "idempotency_conflict"
        | "revoked"
        | "library_missing"
        | "invalid_request"
        | "invalid_idempotency_key";
    }
  | { code: "not_verified" | "library_revoked"; ids: string[] }
  | { code: "unknown_stack" | "unsupported_version" | "invalid"; folder: string | null };
export type LibraryResult<T> =
  | { kind: "done"; value: T }
  | { kind: "stale"; currentRevision: number | null }
  | ({ kind: "refused" } & LibraryRefusal)
  | Failure;
export interface LibraryClient {
  libraryUsage(): Promise<LibraryRead<Schema["LibraryUsageResponse"]>>;
  libraryReleases(cursor?: string): Promise<LibraryRead<Schema["ReleaseList"]>>;
  libraryRelease(
    digest: string,
  ): Promise<LibraryRead<{ value: Schema["ReleaseDetail"]; etag: string | null }>>;
  libraryExport(digest: string): Promise<LibraryRead<Schema["ReleaseDetail"]>>;
  libraryPolicy(): Promise<LibraryRead<Schema["LibraryPolicyView"]>>;
  libraryInstalled(): Promise<LibraryRead<Schema["InstalledLibrary"]>>;
  libraryOutside(): Promise<LibraryRead<OutsidePackagesView>>;
  libraryOutsideSetAside(
    input: OutsideChange & { reason: string },
  ): Promise<LibraryResult<{ revision: number }>>;
  libraryOutsideBringBack(input: OutsideChange): Promise<LibraryResult<{ revision: number }>>;
  projectLibrary(
    projectId: string,
  ): Promise<LibraryRead<{ value: Schema["BindingView"]; etag: string | null }>>;
  libraryImport(
    input: Key & Schema["ImportBody"],
  ): Promise<LibraryResult<Schema["ReleaseRecorded"]["value"]>>;
  libraryApprove(
    input: Revision & { digest: string },
  ): Promise<LibraryResult<Schema["ReleaseRecorded"]["value"]>>;
  libraryWithdraw(
    input: Key & Schema["aegisflow__api__library_commands__RevokeBody"],
  ): Promise<LibraryResult<Schema["RevocationRecorded"]["value"]>>;
  libraryConfirm(
    input: Revision & { projectId: string; scopes: Schema["BindingBody"]["scopes"] },
  ): Promise<LibraryResult<Schema["BindingRecorded"]["value"]>>;
}
