"use client";
import { useEffect, useState } from "react";
import { AskProvider } from "@/features/ask-manager/ask-provider";
import { ServiceNotice } from "@/components/service-notice";
import { ResetNotice } from "@/components/reset-notice";
import { AppShell } from "@/components/app-shell";
import { LocaleProvider, rememberDefaultLocale } from "@/lib/i18n/provider";
import { outsideChanged } from "@/lib/library-outside";
import { pendingGates } from "@/lib/studio-client";
import { StudioProvider, useStudio } from "@/lib/studio-provider";
import { useManagerQuestions } from "@/lib/use-manager-questions";

export function ConnectedShell({
  children,
  source,
}: {
  children: React.ReactNode;
  source: "fixture" | "api";
}) {
  const { client, snapshot, status, projects, projectId, setProject, refresh } = useStudio();
  const questions = useManagerQuestions();
  useEffect(() => {
    if (!client) return;
    let live = true;
    // Không tải được thì giữ ngôn ngữ đang dùng.
    void client.defaultLanguage().then(
      (language) => {
        if (live) rememberDefaultLocale(language);
      },
      () => {},
    );
    return () => {
      live = false;
    };
  }, [client]);
  const [libraryAccess, setLibraryAccess] = useState<{ client: typeof client; readable: boolean } | null>(
    null,
  );
  useEffect(() => {
    let live = true;
    let failed = false;
    let pending = false;
    const check = () => {
      if (!client || pending) return;
      pending = true;
      client
        .libraryReleases()
        .then(
          (result) => {
            if (!live) return;
            failed = result.kind === "unavailable";
            if (result.kind === "done" || result.kind === "not_found" || result.kind === "not_allowed")
              setLibraryAccess({ client, readable: result.kind === "done" });
          },
          () => {
            if (live) failed = true;
          },
        )
        .finally(() => {
          pending = false;
        });
    };
    const retry = () => {
      if (failed) check();
    };
    check();
    window.addEventListener("focus", retry);
    return () => {
      live = false;
      window.removeEventListener("focus", retry);
    };
  }, [client]);
  const readable = libraryAccess?.client === client && libraryAccess.readable;
  const [outside, setOutside] = useState(0);
  useEffect(() => {
    if (!client || !readable) return;
    let live = true;
    // Không đọc được thì giữ số cũ; trang Thư viện báo lỗi riêng.
    const count = () =>
      void client.libraryOutside().then(
        (result) => {
          if (live && result.kind === "done") setOutside(result.value.open);
        },
        () => {},
      );
    count();
    window.addEventListener(outsideChanged, count);
    window.addEventListener("focus", count);
    return () => {
      live = false;
      window.removeEventListener(outsideChanged, count);
      window.removeEventListener("focus", count);
    };
  }, [client, readable]);
  return (
    <AppShell
      libraryOutside={readable ? outside : 0}
      source={source}
      projects={projects.map((project) => ({ id: project.projectId, name: project.name }))}
      currentProject={projects.length ? projectId : null}
      pendingApprovals={(snapshot ? pendingGates(snapshot).length : 0) + questions.length}
      running={status === "ready" && !!snapshot?.requests.some((r) => r.data.status === "running")}
      simulated={client?.simulation !== undefined || snapshot?.simulated === true}
      onProjectChange={setProject}
      onReload={() => void refresh()}
    >
      <ResetNotice />
      <ServiceNotice />
      {children}
    </AppShell>
  );
}

export default function ConsoleShell({
  children,
  source,
}: {
  children: React.ReactNode;
  source: "fixture" | "api";
}) {
  return (
    <LocaleProvider>
      <StudioProvider source={source}>
        <AskProvider>
          <ConnectedShell source={source}>{children}</ConnectedShell>
        </AskProvider>
      </StudioProvider>
    </LocaleProvider>
  );
}
