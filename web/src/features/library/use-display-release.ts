import { useLoad } from "@/features/evaluations/parts";
import { useStudio } from "@/lib/studio-provider";

export function useDisplayRelease(enabled = true) {
  const { client } = useStudio();
  const selection = useLoad(client && enabled ? "display-release" : null, async () => {
    const policy = await client!.libraryPolicy();
    if (policy.kind !== "done") return policy;
    const active = policy.value.policy?.library_digest;
    if (active) return { kind: "done" as const, digest: active, inUse: true };
    let cursor: string | undefined;
    let newest: { digest: string; approvedAt: string | null } | null = null;
    do {
      const page = await client!.libraryReleases(cursor);
      if (page.kind !== "done") return page;
      for (const item of page.value.items) {
        if (item.state === "approved" && (!newest || (item.approvedAt ?? "") > (newest.approvedAt ?? "")))
          newest = item;
      }
      cursor = page.value.nextCursor ?? undefined;
    } while (cursor);
    return { kind: "done" as const, digest: newest?.digest ?? null, inUse: false };
  });
  const digest = selection.data?.kind === "done" ? selection.data.digest : null;
  const release = useLoad(client && digest && enabled ? `display:${digest}` : null, () =>
    client!.libraryRelease(digest!),
  );
  const failed = Boolean(
    selection.error ||
    release.error ||
    selection.data?.kind === "unavailable" ||
    release.data?.kind === "unavailable" ||
    release.data?.kind === "not_found",
  );
  const denied =
    selection.data?.kind === "not_found" ||
    selection.data?.kind === "not_allowed" ||
    release.data?.kind === "not_allowed";
  const detail = !failed && release.data?.kind === "done" ? release.data.value.value : null;
  return {
    detail,
    digest,
    inUse: selection.data?.kind === "done" && selection.data.inUse,
    empty: selection.data?.kind === "done" && !digest,
    loading: !failed && !denied && (!selection.data || Boolean(digest && !release.data)),
    failed,
    denied,
    reload: () => {
      selection.reload();
      release.reload();
    },
  };
}
