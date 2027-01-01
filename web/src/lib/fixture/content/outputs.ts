import { scaffoldAcceptance, scaffoldDesign } from "./scaffold";
import { designSample } from "@/features/system-design/sample";
import { criterionResult } from "./evidence";
import type { ArtifactData, RequestView, StudioSnapshot } from "../../studio-client";
import type { Scope } from "@/generated/contracts";
import { digest, requireSha } from "../state";
import { latestArtifact } from "../artifacts";
import { acceptance } from "./plan";
import { browserQa, contextPack, designCheck, verify } from "./checks";
import { designSpec, requirements, states, diffForTask } from "./project";
export function outputContent(
  name: string,
  s: StudioSnapshot,
  r: RequestView,
  scope: Scope,
  taskKey?: string,
): ArtifactData {
  switch (name) {
    case "intake_facts":
      return {
        kind: name,
        value: { changes_data: false, changes_api: false, large: false, reason: "Simulated request." },
      };
    case "system_design":
      return {
        kind: name,
        value: {
          ...(r.workflow === "scaffold-design" ? scaffoldDesign : designSample),
          scope: r.flags.design === "full" ? "full" : "delta",
        },
      };
    case "system_design_review":
      return {
        kind: name,
        value: {
          findings: [],
          design_digest: latestArtifact(s, r, "system_design")?.data.sha256 ?? digest("simulated-design"),
          same_cli: false,
        },
      };
    case "diff":
      return { kind: "text", value: diffForTask(r, taskKey).text };
    case "context_pack":
      return { kind: name, value: contextPack(r) };
    case "verify":
      return { kind: name, value: verify(r, scope) };
    case "acceptance":
      return {
        kind: name,
        value:
          r.workflow === "scaffold" || r.workflow === "scaffold-design"
            ? scaffoldAcceptance()
            : acceptance(r.plans.at(-1)?.revision ?? 1, r.fixtureCurrentState),
      };
    case "tokens":
      return {
        kind: name,
        value: {
          digest: digest("notes-tokens"),
          used: { "space.menu": "var(--spacing-4)", "color.focus": "var(--ring)" },
          proposed: [
            {
              name: "space.menu-item",
              value: "var(--spacing-3)",
              why: "Keep menu rows comfortable at both desktop widths.",
            },
          ],
        },
      };
    case "prototype":
      return {
        kind: name,
        value: {
          mode: "static_html",
          preview_urls: ["/fixture/design/ready-1440.svg"],
          states,
          components: {
            created: [{ name: "NotebookMenu", path: "src/notes/notebook-menu.tsx" }],
            reused: ["Button", "SearchInput"],
          },
          preview_only_files: ["src/notes/preview.tsx"],
          changes: [{ path: "src/notes/notebook-menu.tsx", task_key: r.plans.at(-1)!.data.tasks[0].key }],
          patch_sha256: digest(designSpec),
          snapshot_id: `snapshot-${r.data.request_id}`,
        },
      };
    case "design_check":
      return {
        kind: name,
        value: designCheck(
          r.designs.at(-1)?.revision ?? 1,
          r.data.key === "REQ-074" && r.designs.length === 1,
        ),
      };
    case "browser_qa":
      return { kind: name, value: browserQa() };
    case "security":
      return {
        kind: name,
        value: {
          passed: r.data.key !== "REQ-073",
          llm_notes: "Simulated deterministic scan; no model was called.",
          findings: [
            {
              file: diffForTask(r).files[0],
              line: 24,
              rule: r.data.key === "REQ-073" ? "workspace-scope-required" : "explicit-link-scope",
              tool: "simulated-semgrep",
              severity: r.data.key === "REQ-073" ? "high" : "low",
              status: r.data.key === "REQ-073" ? "open" : "resolved",
            },
          ],
        },
      };
    case "review":
      return {
        kind: name,
        value: {
          verdict: "approve",
          must_fix: [],
          follow_up: [
            {
              title: "Add a notebook-switching benchmark",
              why: "A larger synthetic notebook would make future performance regressions easier to spot.",
            },
          ],
        },
      };
    case "repro":
      return {
        kind: name,
        value: {
          command: "npm test -- draft-restore",
          exit_code: 1,
          failed_before_fix: true,
          failure_signature: "Expected one restored note, received two",
          file: "tests/draft-restore.test.ts",
          output_tail: "draft-restore: duplicate note assertion failed (Simulated)",
          test_id: "draft-restore",
          test_sha256: digest("draft-restore-test"),
        },
      };
    case "handoff":
      return {
        kind: name,
        value: {
          task_key: taskKey ?? r.plans.at(-1)!.data.tasks[0].key,
          changed_files: diffForTask(r, taskKey ?? r.plans.at(-1)!.data.tasks[0].key).files,
          tests_added: ["literal-title", "keyboard-selection"],
          decisions: ["Use existing spacing tokens; keep the editor unchanged."],
          open_questions: [],
        },
      };
    case "evidence": {
      const v = latestArtifact(s, r, "verify");
      const security = latestArtifact(s, r, "security");
      const review = latestArtifact(s, r, "review");
      if (!v || !security || !review) throw new Error("incomplete_evidence");
      const a = latestArtifact(s, r, "acceptance");
      if (a?.content.kind !== "acceptance") throw new Error("missing_acceptance");
      const contents = {
        base_sha: requireSha(r.baseSha),
        head_sha: requireSha(r.headSha),
        plan_digest: r.plans.at(-1)!.data.digest,
        config_digest: digest("notes-config-v1"),
        design_digest: r.designs.at(-1)?.digest ?? null,
        approval_carryover_id: r.carryovers.length ? r.carryovers[0].etag : null,
        task_checkpoints: r.plans.at(-1)!.data.tasks.flatMap((task) => {
          const row = s.tasks.find((t) => t.data.request_id === r.data.request_id && t.data.key === task.key);
          const attempt = s.attempts.findLast(
            (a) =>
              a.checkpoint &&
              s.stageRuns.some(
                (run) =>
                  run.data.stage_run_id === a.data.stage_run_id &&
                  run.data.scope === "task" &&
                  run.data.task_id === row?.data.task_id,
              ) &&
              a.outputArtifactIds.some((id) =>
                s.artifacts.some(
                  (artifact) => artifact.data.id === id && artifact.data.head_sha === r.headSha,
                ),
              ),
          );
          return attempt?.checkpoint ? [attempt.checkpoint.record_id] : [];
        }),
        criteria: a.content.value.criteria.map((c) => ({
          id: c.id,
          task_keys: r.plans
            .at(-1)!
            .data.tasks.filter((t) => t.criteria.includes(c.id))
            .map((t) => t.key),
          artifact_ids: [v.data.id],
          result: criterionResult(s, r, c),
        })),
        verify_id: v.data.id,
        security_id: security.data.id,
        review_id: review.data.id,
        browser_qa_id: latestArtifact(s, r, "browser_qa")?.data.id ?? null,
      };
      return { kind: name, value: { ...contents, digest: digest(contents) } };
    }
    case "pr":
      return {
        kind: name,
        value: {
          base_sha: requireSha(r.baseSha),
          head_sha: requireSha(r.headSha),
          evidence_digest: latestArtifact(s, r, "evidence")!.data.sha256,
          branch: `notes/${r.data.key.toLowerCase()}`,
          repo: "owner/notes-simulated",
          number: Number(r.data.key.slice(4)),
          url: `http://localhost/simulated-pr/${r.data.key}`,
        },
      };
    default:
      return {
        kind: "text",
        value:
          name === "design_spec"
            ? `${designSpec}${r.designFeedback ? ` Review response: ${r.designFeedback}` : ""}`
            : name === "requirements"
              ? r.workflow === "scaffold" || r.workflow === "scaffold-design"
                ? "Build the agreed template scaffold. Implement app-specific features in a later feature request."
                : requirements
              : name === "diff"
                ? "Changes keep the note editor stable and wrap long titles safely."
                : name === "lessons"
                  ? "Keep imported text escaped and add a long-title regression case before changing layout."
                  : "Simulated notes project artifact; see the linked structured evidence.",
      };
  }
}
