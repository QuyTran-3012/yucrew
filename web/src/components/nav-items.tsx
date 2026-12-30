import {
  Activity,
  BookOpen,
  LibraryBig,
  Boxes,
  ClipboardCheck,
  FileText,
  FolderGit2,
  FlaskConical,
  Gauge,
  History,
  LayoutDashboard,
  Route,
  Puzzle,
  Settings,
  Terminal,
  Shield,
  Wallet,
  type LucideIcon,
} from "lucide-react";
import type { MessageKey } from "@/lib/i18n/en";
export type NavItem = { label: MessageKey; icon: LucideIcon; href?: string };
export const workspaceItems: NavItem[] = [
  { label: "overview.title", icon: LayoutDashboard, href: "/overview" },
  { label: "manager", icon: Gauge, href: "/manager" },
  { label: "repositories.title", icon: FolderGit2, href: "/workspace/repositories" },
  { label: "requests.title", icon: FileText, href: "/requests" },
  { label: "runs.title", icon: Activity, href: "/runs" },
  { label: "approvals.title", icon: ClipboardCheck, href: "/approvals" },
  { label: "fleet", icon: Boxes, href: "/fleet" },
  { label: "cost", icon: Wallet, href: "/cost" },
];
export const knowledgeItems: NavItem[] = [
  { label: "runtime.title", icon: Terminal, href: "/workspace/runtime" },
  { label: "assignments.title", icon: Route, href: "/workspace/assignments" },
  { label: "skills", icon: Puzzle, href: "/workspace/skills" },
  { label: "library", icon: LibraryBig, href: "/library" },
  { label: "knowledge", icon: BookOpen, href: "/knowledge" },
  { label: "agents.title", icon: Boxes, href: "/workspace/agents" },
];
export const systemItems: NavItem[] = [
  { label: "systemPage", icon: Boxes, href: "/admin/system" },
  { label: "settings", icon: Settings, href: "/admin/settings" },
  { label: "evaluation.title", icon: FlaskConical, href: "/evaluations" },
  { label: "audit", icon: History, href: "/admin/audit" },
  { label: "guardrails", icon: Shield, href: "/admin/guardrails" },
];
