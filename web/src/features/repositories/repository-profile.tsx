"use client";
import { GitHubTokenPanel } from "./github-token-panel";
import { useCallback, useEffect, useRef, useState } from "react";
import type { RepositoryResult, RepositoryView, Versioned } from "@/lib/studio-client";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import { useT } from "@/lib/i18n/provider";
import { useWritable } from "@/components/async-state";
import { Button } from "@/components/ui/button";
import { Select, SelectField } from "@/components/ui/select";
import { SimulatedAction } from "@/components/simulated-badge";
import { CommandFeedback } from "./command-result";
type Input = Versioned & { repositoryId: string; profileRef: string };
export function RepositoryProfile({
  repository,
  onChange,
}: {
  repository: RepositoryView;
  onChange: () => void;
}) {
  const { client } = useStudio();
  const writable = useWritable();
  const t = useT();
  const [profiles, setProfiles] = useState<string[]>([]);
  const [profile, setProfile] = useState(repository.data.profile_ref);
  const [busy, setBusy] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const [result, setResult] = useState<RepositoryResult | null>(null);
  const retryBody = useRef<Omit<Input, "idempotencyKey"> | null>(null);
  useEffect(() => {
    let live = true;
    if (client)
      void client.listRepositoryProfiles(repository.data.project_id).then(
        (p) => {
          if (live) setProfiles(p);
        },
        () => {
          if (live) setProfiles([]);
        },
      );
    return () => {
      live = false;
    };
  }, [client, repository.data.project_id]);
  const send = useCallback(
    (input: Input) => {
      if (!client) throw new Error("client_unavailable");
      return client.updateRepositoryProfile(input);
    },
    [client],
  );
  const command = useCommandIntent<Input, { repositoryId: string; operationId?: string }, RepositoryResult>(
    send,
  );
  async function save() {
    if (busy) return;
    const body =
      unknown && retryBody.current
        ? retryBody.current
        : {
            projectId: repository.data.project_id,
            repositoryId: repository.data.repository_id,
            revision: repository.data.revision,
            etag: repository.etag,
            profileRef: profile,
          };
    retryBody.current = body;
    setBusy(true);
    setUnknown(false);
    try {
      setResult(await command(body));
      onChange();
    } catch {
      setUnknown(true);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="space-y-3 border-t border-border pt-4">
      <SelectField htmlFor="binding-profile" label={t("repositories.profile")} layout="stacked">
        <Select
          id="binding-profile"
          className="w-full"
          value={profile}
          disabled={busy || !writable || repository.data.status === "archived"}
          onChange={(event) => {
            setProfile(event.target.value);
            setResult(null);
            setUnknown(false);
          }}
        >
          {profiles.map((p) => (
            <option key={p} value={p}>
              {p}
            </option>
          ))}
        </Select>
      </SelectField>
      {profile !== repository.data.profile_ref && (
        <p role="status" className="text-sm text-warning">
          {t("repositories.invalidated")}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant="outline"
          disabled={
            busy ||
            !writable ||
            (!unknown && profile === repository.data.profile_ref) ||
            ["checking", "cloning", "syncing", "archived"].includes(repository.data.status)
          }
          onClick={() => void save()}
        >
          {t(busy ? "repositories.busy" : "repositories.saveProfile")}
        </Button>
        <SimulatedAction />
      </div>
      <GitHubTokenPanel
        projectId={repository.data.project_id}
        repositoryUrl={repository.data.url}
        profileRef={profile || repository.data.profile_ref}
        onSaved={onChange}
      />
      <CommandFeedback result={result} unknown={unknown} onRefresh={onChange} />
    </div>
  );
}
