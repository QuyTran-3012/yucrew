"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useStudio } from "@/lib/studio-provider";
import type { GitHubTokenStatus } from "@/lib/github-token";
import type { RepositoryBinding } from "@/generated/contracts";
import type { RepositoryCheck } from "@/lib/studio-client";

const ADDRESS_PREFIX = "aegisflow-existing-repository:";
const IDEMPOTENCY_KEY = "aegisflow-existing-project-idempotency";
const PROFILE_REF = "default";

function subscribeProjectUrl(onChange: () => void) {
  window.addEventListener("popstate", onChange);
  window.addEventListener("aegisflow-project-url-change", onChange);
  return () => {
    window.removeEventListener("popstate", onChange);
    window.removeEventListener("aegisflow-project-url-change", onChange);
  };
}

function projectUrlSnapshot() {
  return new URL(window.location.href).searchParams.get("project");
}

export function useProjectIdFromUrl() {
  return useSyncExternalStore(subscribeProjectUrl, projectUrlSnapshot, () => null);
}

function intentUrlSnapshot() {
  return new URL(window.location.href).searchParams.get("intent");
}

export function useIntentIdFromUrl() {
  return useSyncExternalStore(subscribeProjectUrl, intentUrlSnapshot, () => null);
}

export type ExistingProjectStep = 1 | 2 | 3;
export type ExistingProjectState = {
  ready: boolean;
  projectId: string | null;
  name: string;
  address: string;
  branch: string;
  step: ExistingProjectStep;
  busy: boolean;
  error: string;
  fieldError: "name" | "address" | "branch" | "";
  tokenStatus: GitHubTokenStatus | null;
  check: RepositoryCheck | null;
  connected: RepositoryBinding | null;
  alreadyConnectedProject: { projectId: string; projectName: string } | null;
  editingConnected: boolean;
  setFieldError: (value: "name" | "address" | "branch" | "") => void;
  setStep: (value: ExistingProjectStep) => void;
  setName: (value: string) => void;
  setAddress: (value: string) => void;
  setBranch: (value: string) => void;
  setEditingConnected: (value: boolean) => void;
  continueStepOne: () => Promise<void>;
  tokenStatusChanged: (status: GitHubTokenStatus) => void;
  connect: () => Promise<void>;
};

function readAddress(projectId: string): string {
  try {
    return window.sessionStorage.getItem(`${ADDRESS_PREFIX}${projectId}`) ?? "";
  } catch {
    return "";
  }
}

function saveAddress(projectId: string, address: string) {
  try {
    window.sessionStorage.setItem(`${ADDRESS_PREFIX}${projectId}`, address);
  } catch {
    // The server project remains recoverable; step one will ask for the address again.
  }
}

function clearAddress(projectId: string) {
  try {
    window.sessionStorage.removeItem(`${ADDRESS_PREFIX}${projectId}`);
  } catch {
    // The server binding is the source of truth after registration.
  }
}

function idempotencyKey(): string {
  try {
    const saved = window.localStorage.getItem(IDEMPOTENCY_KEY);
    if (saved) return saved;
    const created = Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");
    window.localStorage.setItem(IDEMPOTENCY_KEY, created);
    return created;
  } catch {
    return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  }
}

function rotateIdempotencyKey() {
  try {
    window.localStorage.removeItem(IDEMPOTENCY_KEY);
  } catch {
    // A fresh in-memory key still allows this one retry.
  }
  return idempotencyKey();
}

function requestKey(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
}

function repositoryAddressIsValid(value: string) {
  try {
    const url = new URL(value.trim());
    const parts = url.pathname.split("/").filter(Boolean);
    return (
      url.protocol === "https:" &&
      url.hostname === "github.com" &&
      !url.username &&
      !url.password &&
      !url.search &&
      !url.hash &&
      parts.length === 2 &&
      parts.every((part) => part !== "." && part !== "..")
    );
  } catch {
    return false;
  }
}

function normalizedAddress(value: string) {
  return value
    .trim()
    .replace(/\/$/, "")
    .replace(/\.git$/, "")
    .toLowerCase();
}

export function useExistingRepository(): ExistingProjectState {
  const { client } = useStudio();
  const urlProjectId = useProjectIdFromUrl();
  const [createdProjectId, setCreatedProjectId] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [addressState, setAddressState] = useState<string | null>(null);
  const restoredAddress = urlProjectId ? readAddress(urlProjectId) : "";
  const address = addressState ?? restoredAddress;
  const projectId = createdProjectId ?? urlProjectId;
  const addressRef = useRef(address);
  const [stepState, setStepState] = useState<ExistingProjectStep | null>(null);
  const step = stepState ?? (urlProjectId && restoredAddress ? 2 : 1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [fieldError, setFieldError] = useState<"name" | "address" | "branch" | "">("");
  const [tokenStatus, setTokenStatus] = useState<GitHubTokenStatus | null>(null);
  const [check, setCheck] = useState<RepositoryCheck | null>(null);
  const [connected, setConnected] = useState<RepositoryBinding | null>(null);
  const [alreadyConnectedProject, setAlreadyConnectedProject] = useState<{
    projectId: string;
    projectName: string;
  } | null>(null);
  const [editingConnected, setEditingConnected] = useState(false);
  const [branch, setBranch] = useState("main");
  const [repositoryRefresh, setRepositoryRefresh] = useState(0);
  const checkingRef = useRef<string | null>(null);
  const checkedAddressRef = useRef<string | null>(null);

  useEffect(() => {
    addressRef.current = address;
  }, [address]);

  useEffect(() => {
    if (!projectId || !client) return;
    let active = true;
    void client.listProjects().then(
      (projects) => {
        if (active) setName(projects.find((item) => item.projectId === projectId)?.name ?? "");
      },
      () => {
        if (active) setError("load_project");
      },
    );
    return () => {
      active = false;
    };
  }, [client, projectId]);

  useEffect(() => {
    if (!projectId || !client) return;
    let active = true;
    void client.listRepositories(projectId).then(
      (result) => {
        if (!active) return;
        const currentAddress = addressRef.current;
        const existing = currentAddress
          ? result.items.find((item) => normalizedAddress(item.url) === normalizedAddress(currentAddress))
          : result.items.length === 1
            ? result.items[0]
            : undefined;
        if (existing) {
          setAddressState(existing.url);
          setConnected(existing);
          setEditingConnected(false);
          setBranch(existing.default_branch);
          setStepState(3);
          clearAddress(projectId);
        }
      },
      () => {
        if (active) setError("load_repository");
      },
    );
    return () => {
      active = false;
    };
  }, [client, projectId, repositoryRefresh]);

  const checkSavedToken = useCallback(
    async (status: GitHubTokenStatus) => {
      if (!client || !projectId || !address || !status.stored || status.simulated) return;
      const key = `${status.etag}:${address}`;
      if (checkingRef.current === key) return;
      checkingRef.current = key;
      setBusy(true);
      setError("");
      try {
        const result = await client.checkRepositoryAccess({
          projectId,
          url: address,
          profileRef: PROFILE_REF,
          defaultBranch: "main",
          idempotencyKey: requestKey(),
        });
        if (result.kind === "recorded") {
          setCheck(result.value);
          setBranch(result.value.defaultBranch);
          setStepState(3);
        } else {
          setCheck(null);
          const reason = result.kind === "blocked" ? (result.reasons[0] ?? "check_failed") : result.kind;
          setError(reason);
        }
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : "check_failed");
      } finally {
        setBusy(false);
      }
    },
    [address, client, projectId],
  );

  const tokenStatusChanged = useCallback(
    (status: GitHubTokenStatus) => {
      setTokenStatus(status);
      if (status.stored && !check && !connected) {
        setStepState(2);
        setAddressState((current) => current ?? address);
      }
      if (status.simulated) {
        setStepState(2);
        setCheck(null);
        return;
      }
      if (status.stored && status.state === "saved") void checkSavedToken(status);
    },
    [address, check, checkSavedToken, connected],
  );

  const continueStepOne = useCallback(async () => {
    if (!client) {
      setError("load_project");
      return;
    }
    setError("");
    const trimmedName = name.trim();
    if (!trimmedName) {
      setFieldError("name");
      return;
    }
    if (!repositoryAddressIsValid(address)) {
      setFieldError("address");
      return;
    }
    setFieldError("");
    setBusy(true);
    try {
      let currentId = projectId;
      if (!currentId) {
        let result;
        try {
          result = await client.createProject({ name: trimmedName }, idempotencyKey());
        } catch (cause) {
          if (!(cause instanceof Error) || cause.message !== "idempotency_conflict") throw cause;
          result = await client.createProject({ name: trimmedName }, rotateIdempotencyKey());
        }
        currentId = result.projectId;
        try {
          window.localStorage.removeItem(IDEMPOTENCY_KEY);
        } catch {
          // The URL and project id remain the durable continuation point.
        }
        const url = new URL(window.location.href);
        url.searchParams.set("project", currentId);
        window.history.replaceState(null, "", url);
        setCreatedProjectId(currentId);
      }
      // Một địa chỉ khác thì kết quả kiểm và lời báo của địa chỉ trước không còn đúng.
      if (checkedAddressRef.current !== address.trim()) {
        checkedAddressRef.current = address.trim();
        checkingRef.current = null;
        setCheck(null);
        setAlreadyConnectedProject(null);
      }
      saveAddress(currentId, address.trim());
      setAddressState(address.trim());
      setName(trimmedName);
      setStepState(2);
      setRepositoryRefresh((current) => current + 1);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "response_lost");
    } finally {
      setBusy(false);
    }
  }, [address, client, name, projectId]);

  const connect = useCallback(async () => {
    if (!client || !projectId || (!check && !(connected && editingConnected))) return;
    const trimmedBranch = branch.trim();
    if (!trimmedBranch) {
      setFieldError("branch");
      return;
    }
    setFieldError("");
    setBusy(true);
    setError("");
    setAlreadyConnectedProject(null);
    try {
      if (connected && editingConnected) {
        const current = await client.getRepositoryView(projectId, connected.repository_id);
        const updated = await client.updateRepositoryProfile({
          projectId,
          repositoryId: connected.repository_id,
          defaultBranch: trimmedBranch,
          revision: current.data.revision,
          etag: current.etag,
          idempotencyKey: requestKey(),
        });
        if (updated.kind !== "recorded") {
          setError(
            updated.kind === "blocked"
              ? (updated.reasons[0] ?? "connect_failed")
              : updated.kind === "conflict"
                ? updated.code
                : updated.kind,
          );
          return;
        }
        const repositories = await client.listRepositories(projectId);
        const binding = repositories.items.find((item) => item.repository_id === connected.repository_id);
        if (!binding) {
          setError("response_lost");
          return;
        }
        setConnected(binding);
        setEditingConnected(false);
        setBranch(binding.default_branch);
        return;
      }
      if (!check) return;
      const result = await client.registerRepository({
        projectId,
        url: check.url,
        profileRef: check.profileRef,
        defaultBranch: trimmedBranch,
        idempotencyKey: requestKey(),
      });
      if (result.kind === "recorded") {
        const repositories = await client.listRepositories(projectId);
        const binding = repositories.items.find(
          (item) => normalizedAddress(item.url) === normalizedAddress(check.url),
        );
        if (binding) {
          setConnected(binding);
          setEditingConnected(false);
          clearAddress(projectId);
          setStepState(3);
        } else {
          setError("response_lost");
        }
      } else {
        if (result.kind === "conflict" && result.project) setAlreadyConnectedProject(result.project);
        setError(
          result.kind === "blocked"
            ? (result.reasons[0] ?? "connect_failed")
            : result.kind === "conflict"
              ? result.code
              : result.kind,
        );
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "connect_failed");
    } finally {
      setBusy(false);
    }
  }, [branch, check, client, connected, editingConnected, projectId]);

  return {
    ready: client !== null,
    projectId,
    name,
    address,
    branch,
    step,
    busy,
    error,
    fieldError,
    tokenStatus,
    check,
    connected,
    alreadyConnectedProject,
    editingConnected,
    setFieldError,
    setStep: setStepState,
    setName,
    setAddress: setAddressState,
    setBranch,
    setEditingConnected,
    continueStepOne,
    tokenStatusChanged,
    connect,
  };
}
