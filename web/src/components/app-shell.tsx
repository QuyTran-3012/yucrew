"use client";
import { useState } from "react";
import { WriteNotice } from "./write-notice";
import { useWideAsk } from "@/features/ask-manager/messages";
import { useOptionalAsk } from "@/features/ask-manager/ask-provider";
import { navigate } from "@/features/session/navigate";
import { Button } from "./ui/button";
import { createSessionClient } from "@/lib/api/session";
import Image from "next/image";
import { Folder, Sparkles } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useLocale, useT } from "@/lib/i18n/provider";
import { SimulatedBadge } from "./simulated-badge";
import { LiveRegionProvider } from "./live-region";
import { LiveDot } from "./live";
import { knowledgeItems, systemItems, workspaceItems, type NavItem } from "./nav-items";
import { Select } from "./ui/select";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "./ui/tooltip";
export type ShellProject = { id: string; name: string };
export function AppShell({
  children,
  projects,
  currentProject,
  pendingApprovals,
  running = false,
  simulated,
  onProjectChange,
  source = "fixture",
  libraryOutside = 0,
  onReload,
}: {
  children: React.ReactNode;
  projects: readonly ShellProject[];
  currentProject: string | null;
  pendingApprovals: number;
  running?: boolean;
  simulated: boolean;
  onProjectChange: (id: string) => void;
  source?: "fixture" | "api";
  libraryOutside?: number;
  onReload?: () => void;
}) {
  const t = useT();
  const ask = useOptionalAsk();
  const overlay = !useWideAsk();
  const [logoutFailed, setLogoutFailed] = useState(false);
  const [loggingOut, setLoggingOut] = useState(false);
  async function logout() {
    setLoggingOut(true);
    setLogoutFailed(false);
    try {
      await createSessionClient({
        origin: window.location.origin,
        fetch: window.fetch.bind(window),
      }).logout();
      sessionStorage.setItem("yucrew.signed-out", "1");
      navigate("/login");
    } catch {
      setLogoutFailed(true);
    } finally {
      setLoggingOut(false);
    }
  }
  const { locale, setLocale } = useLocale();
  const path = usePathname();
  const current = [...workspaceItems, ...knowledgeItems, ...systemItems].find(
    (item) => item.href && (path === item.href || path.startsWith(`${item.href}/`)),
  );
  function navigation(items: NavItem[]) {
    return items.map(({ label, href, icon: Icon }) => {
      const name = t(label);
      const total = label === "approvals.title" ? pendingApprovals : label === "library" ? libraryOutside : 0;
      const count = total > 0 ? total : null;
      const accessible = `${name}${count === null ? "" : ` · ${t(label === "library" ? "outsideCount" : "pendingCount", { count })}`}${href ? "" : ` · ${t("coming")}`}`;
      const active = href && (path === href || path.startsWith(`${href}/`));
      const content = (
        <>
          <span className="sr-only">{accessible}</span>
          <span aria-hidden="true" className="relative shrink-0">
            <Icon size={18} aria-hidden="true" />
            {count !== null && (
              <span
                aria-hidden="true"
                className="absolute -right-3 -top-2 rounded bg-selected px-1 text-xs text-selected-foreground xl:hidden"
              >
                {count}
              </span>
            )}
          </span>
          <span aria-hidden="true" className="hidden min-w-0 flex-1 whitespace-nowrap leading-tight xl:block">
            {name}
          </span>
          {label === "runs.title" && running && <LiveDot className="hidden text-info xl:inline-flex" />}
          {!href && (
            <span aria-hidden="true" className="-ml-2 hidden text-xs text-muted-foreground xl:inline">
              M4
            </span>
          )}
          {count !== null && (
            <span
              aria-hidden="true"
              className="hidden rounded bg-selected px-1 text-xs text-selected-foreground xl:inline"
            >
              {count}
            </span>
          )}
        </>
      );
      const classes = `relative flex h-10 items-center justify-center gap-2.5 rounded-md px-3 text-sm font-medium xl:justify-start ${href ? "text-sidebar-foreground hover:bg-sidebar-accent" : "text-muted-foreground"} ${active ? "bg-selected text-foreground before:absolute before:inset-y-1 before:left-0 before:w-1 before:rounded before:bg-brand" : ""}`;
      const element = href ? (
        <Link href={href} prefetch={false} aria-current={active ? "page" : undefined} className={classes}>
          {content}
        </Link>
      ) : (
        <span role="link" tabIndex={0} aria-disabled="true" className={classes}>
          {content}
        </span>
      );
      return (
        <Tooltip key={label}>
          <TooltipTrigger asChild>{element}</TooltipTrigger>
          <TooltipContent side="right">{accessible}</TooltipContent>
        </Tooltip>
      );
    });
  }
  return (
    <LiveRegionProvider>
      <TooltipProvider delayDuration={200}>
        <div className="min-h-screen text-sm">
          <WriteNotice onReload={onReload} />
          <a
            inert={ask?.isOpen && overlay}
            href="#main-content"
            className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded focus:bg-popover focus:p-3"
          >
            {t("skip")}
          </a>
          <aside className="fixed inset-y-0 left-0 w-(--layout-sidebar-rail) overflow-y-auto border-r border-sidebar-border bg-sidebar px-2 xl:w-(--layout-sidebar) xl:px-3">
            <div inert={ask?.isOpen && overlay}>
              <Link
                href="/overview"
                className="my-4 flex min-h-10 items-center justify-center gap-3 rounded-md xl:justify-start xl:px-2"
              >
                <Image src="/brand/yucrew-icon.svg" width={36} height={36} alt="" />
                <span className="sr-only">{t("dashboard")}</span>
                <span aria-hidden="true" className="hidden xl:block">
                  <span className="block text-base font-semibold text-foreground">YuCrew</span>
                  <span className="block text-xs text-muted-foreground">{t("agentOperations")}</span>
                </span>
              </Link>
              <div
                className="relative mx-auto mb-3 flex h-10 w-10 items-center justify-center rounded-md border border-border focus-within:outline-3 focus-within:outline-offset-2 focus-within:outline-ring xl:focus-within:outline-0 xl:h-11 xl:w-full xl:justify-start xl:px-3"
                title={projects.find((project) => project.id === currentProject)?.name ?? t("noProjects")}
              >
                <Folder size={18} aria-hidden="true" className="shrink-0 text-muted-foreground" />
                <Select
                  aria-label={t("project")}
                  value={currentProject ?? ""}
                  disabled={projects.length === 0}
                  onChange={(event) => onProjectChange(event.target.value)}
                  className="absolute inset-0 h-full w-full cursor-pointer opacity-0 xl:border-0 xl:bg-transparent xl:pl-10 xl:opacity-100 xl:hover:bg-transparent"
                >
                  {projects.length === 0 ? (
                    <option value="">{t("noProjects")}</option>
                  ) : (
                    projects.map((project) => (
                      <option key={project.id} value={project.id}>
                        {project.name}
                      </option>
                    ))
                  )}
                </Select>
              </div>
              <nav aria-label={t("workspace")}>
                <h2 className="hidden px-3 pb-2 pt-3 text-xs font-semibold uppercase text-muted-foreground xl:block">
                  {t("workspace")}
                </h2>
                {navigation(workspaceItems)}
                <div role="group" aria-label={t("aiKnowledge")}>
                  <h2 className="hidden px-3 pb-2 pt-5 text-xs font-semibold uppercase text-muted-foreground xl:block">
                    {t("aiKnowledge")}
                  </h2>
                  {navigation(knowledgeItems)}
                </div>
                <h2 className="hidden px-3 pb-2 pt-5 text-xs font-semibold uppercase text-muted-foreground xl:block">
                  {t("system")}
                </h2>
                {navigation(systemItems)}
              </nav>
            </div>
            {ask && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    data-ask-button
                    variant="outline"
                    aria-expanded={ask.isOpen}
                    aria-label="Ask Manager"
                    className={`mt-3 w-full ${ask.isOpen ? "bg-selected text-selected-foreground" : ""}`}
                    onClick={() => (ask.isOpen ? ask.close() : ask.openAsk())}
                  >
                    <Sparkles size={18} aria-hidden="true" />
                    <span className="hidden xl:inline">Ask Manager</span>
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="right">Ask Manager</TooltipContent>
              </Tooltip>
            )}
          </aside>
          <div className="ml-(--layout-sidebar-rail) min-w-0 xl:ml-(--layout-sidebar)">
            <main
              inert={ask?.isOpen && overlay}
              id="main-content"
              tabIndex={-1}
              className={`relative mx-auto min-w-0 max-w-(--layout-content-max) p-6 [--shell-controls:0px] sm:[--shell-controls:10.5rem] xl:p-8 ${source === "api" ? "sm:[--shell-controls:18rem]" : ""}`}
            >
              <div className="mb-4 flex items-center justify-end gap-2 sm:absolute sm:right-6 sm:top-6 sm:z-10 sm:mb-0 xl:right-8 xl:top-8">
                {simulated && <SimulatedBadge />}
                {source === "api" && (
                  <Button variant="outline" disabled={loggingOut} onClick={() => void logout()}>
                    {t("signOut")}
                  </Button>
                )}
                <Button
                  variant="outline"
                  aria-label={t("switchLanguage")}
                  onClick={() => setLocale(locale === "en" ? "vi" : "en")}
                  className="h-10 min-w-10 rounded-md border border-input px-2 text-sm font-medium hover:bg-accent focus-visible:outline-3 focus-visible:outline-offset-2 focus-visible:outline-ring"
                >
                  {locale === "en" ? "VI" : "EN"}
                </Button>
              </div>
              {logoutFailed && (
                <p role="alert" className="mb-4 text-right text-sm pr-shell-controls">
                  {t("signOutFailed")}
                </p>
              )}
              {current && (
                <nav
                  aria-label={locale === "vi" ? "Đường dẫn" : "Breadcrumb"}
                  className="mb-3 text-sm text-muted-foreground"
                >
                  {t(current.label)}
                </nav>
              )}
              {children}
            </main>
          </div>
        </div>
      </TooltipProvider>
    </LiveRegionProvider>
  );
}
