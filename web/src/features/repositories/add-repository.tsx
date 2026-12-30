"use client";
import { GitHubTokenPanel } from "./github-token-panel";
import { useCallback, useEffect, useRef, useState } from "react";
import { Plus } from "lucide-react";
import { useCommandIntent, useStudio } from "@/lib/studio-provider";
import type {
  RepositoryCommandResult,
  NewRepository,
  RepositoryCheck,
  RepositoryResult,
  WriteKey,
} from "@/lib/studio-client";
import { useT } from "@/lib/i18n/provider";
import { useWritable } from "@/components/async-state";
import { SimulatedAction } from "@/components/simulated-badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectField } from "@/components/ui/select";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { PermissionResult } from "./permission-result";
import { CommandFeedback } from "./command-result";
type Project = { projectId: string; name: string };
export function AddRepository({ projects, onAdded }: { projects: Project[]; onAdded: () => void }) {
  const { client } = useStudio();
  const writable = useWritable();
  const t = useT();
  const [open, setOpen] = useState(false);
  const [url, setUrl] = useState("");
  const [projectId, setProjectId] = useState("");
  const [profileRef, setProfileRef] = useState("");
  const [profiles, setProfiles] = useState<string[]>([]);
  const [check, setCheck] = useState<RepositoryCheck | null>(null);
  const [invalidated, setInvalidated] = useState(false);
  const [busy, setBusy] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const [result, setResult] = useState<RepositoryResult | null>(null);
  const urlInput = useRef<HTMLInputElement>(null);
  const liveCheck = check && check.profileRef === profileRef ? check : null;
  useEffect(() => {
    let live = true;
    if (client && projectId)
      void client.listRepositoryProfiles(projectId).then(
        (value) => {
          if (live) setProfiles(value);
        },
        () => {
          if (live) setProfiles([]);
        },
      );
    return () => {
      live = false;
    };
  }, [client, projectId]);
  const sendCheck = useCallback(
    (input: NewRepository & WriteKey) => {
      if (!client) throw new Error("client_unavailable");
      return client.checkRepositoryAccess(input);
    },
    [client],
  );
  const checkIntent = useCommandIntent<
    NewRepository & WriteKey,
    RepositoryCheck,
    RepositoryCommandResult<RepositoryCheck>
  >(sendCheck);
  const sendRegister = useCallback(
    (input: NewRepository & WriteKey) => {
      if (!client) throw new Error("client_unavailable");
      return client.registerRepository(input);
    },
    [client],
  );
  const register = useCommandIntent<
    NewRepository & WriteKey,
    { repositoryId: string; operationId?: string },
    RepositoryResult
  >(sendRegister);
  function invalidate() {
    if (check) setInvalidated(true);
    setCheck(null);
    setResult(null);
    setUnknown(false);
  }
  async function inspect() {
    if (busy) return;
    setBusy(true);
    setUnknown(false);
    try {
      const response = await checkIntent({ projectId, url, profileRef });
      if (response.kind === "recorded") {
        setCheck(response.value);
        setInvalidated(false);
        setResult(null);
      } else {
        setResult(response);
        if (response.kind === "blocked" && response.reasons.includes("invalid_repository_url")) {
          setUrl("");
          urlInput.current?.focus();
        }
      }
    } catch {
      setUnknown(true);
    } finally {
      setBusy(false);
    }
  }
  async function confirm() {
    if (busy || !liveCheck) return;
    setBusy(true);
    setUnknown(false);
    try {
      const response = await register({
        projectId,
        url: liveCheck.url,
        profileRef,
        defaultBranch: liveCheck.defaultBranch,
      });
      setResult(response);
      if (response.kind === "recorded") {
        setOpen(false);
        setUrl("");
        setProjectId("");
        setProfileRef("");
        setCheck(null);
        setInvalidated(false);
        onAdded();
      }
    } catch {
      setUnknown(true);
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog
      open={open}
      onOpenChange={(value) => {
        if (!busy) setOpen(value);
      }}
    >
      <DialogTrigger asChild>
        <Button disabled={!writable || !projects.length} variant={open ? "outline" : "default"}>
          <Plus aria-hidden="true" size={16} />
          {t("repositories.add")}
        </Button>
      </DialogTrigger>
      <DialogContent className="max-h-[90vh] overflow-y-auto">
        <DialogTitle className="text-xl font-semibold">{t("repositories.add")}</DialogTitle>
        <DialogDescription className="my-3 text-sm text-muted-foreground">
          {t("repositories.stepHelp")}
        </DialogDescription>
        <p id="repository-url-help" className="mb-4 text-sm text-muted-foreground">
          {t("repositories.help")}
        </p>
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void confirm();
          }}
          className="space-y-4"
        >
          <div className="space-y-2">
            <label className="block" htmlFor="repository-url">
              {t("repositories.url")}
            </label>
            <Input
              id="repository-url"
              className="w-full"
              ref={urlInput}
              value={url}
              disabled={busy || !writable}
              autoComplete="off"
              spellCheck={false}
              aria-describedby="repository-url-help repository-form-status"
              aria-invalid={result?.kind === "blocked" && result.reasons.includes("invalid_repository_url")}
              onChange={(event) => {
                invalidate();
                setUrl(event.target.value);
              }}
            />
          </div>
          <div className="space-y-2">
            <SelectField htmlFor="repository-project" label={t("repositories.project")} layout="stacked">
              <Select
                id="repository-project"
                className="w-full"
                value={projectId}
                disabled={busy || !writable}
                onChange={(event) => {
                  invalidate();
                  setProjectId(event.target.value);
                  setProfileRef("");
                  setProfiles([]);
                }}
              >
                <option value="">{t("repositories.choose")}</option>
                {projects.map((p) => (
                  <option key={p.projectId} value={p.projectId}>
                    {p.name}
                  </option>
                ))}
              </Select>
            </SelectField>
          </div>
          <div className="space-y-2">
            <SelectField htmlFor="repository-profile" label={t("repositories.profile")} layout="stacked">
              <Select
                id="repository-profile"
                className="w-full"
                value={profileRef}
                disabled={busy || !writable || !projectId}
                onChange={(event) => {
                  invalidate();
                  setProfileRef(event.target.value);
                }}
              >
                <option value="">{t("repositories.chooseProfile")}</option>
                {profiles.map((profile) => (
                  <option key={profile} value={profile}>
                    {profile}
                  </option>
                ))}
              </Select>
            </SelectField>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="outline"
              disabled={busy || !writable || !url || !projectId || !profileRef}
              onClick={() => void inspect()}
            >
              {t(busy ? "repositories.busy" : "repositories.check")}
            </Button>
          </div>
          <div id="repository-form-status" role="status">
            {invalidated && <p className="mb-3 text-warning">{t("repositories.invalidated")}</p>}
            <PermissionResult
              permissions={liveCheck?.permissions ?? { can_read: null, can_push: null, can_open_pr: null }}
              checkedAt={liveCheck?.checkedAt}
              source={liveCheck?.source}
            />
          </div>
          <CommandFeedback result={result} unknown={unknown} />
          <div className="flex flex-wrap items-center justify-end gap-2">
            <DialogClose asChild>
              <Button variant="outline" disabled={busy}>
                {t("repositories.cancel")}
              </Button>
            </DialogClose>
            <SimulatedAction />
            <Button type="submit" disabled={busy || !writable || liveCheck?.permissions.can_read !== true}>
              {t(busy ? "repositories.busy" : "repositories.confirm")}
            </Button>
          </div>
        </form>
        {projectId && url && (
          <GitHubTokenPanel
            projectId={projectId}
            repositoryUrl={url}
            profileRef={profileRef || undefined}
            onSaved={(ref) => {
              setProfileRef(ref);
              void client?.listRepositoryProfiles(projectId).then(setProfiles);
            }}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}
