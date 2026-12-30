import { comparisonName } from "@/lib/comparison-key";
import type { PlanTask } from "@/generated/contracts";
import type { ArtifactView } from "@/lib/studio-client";

export function planChanges(before: readonly PlanTask[], after: readonly PlanTask[]) {
  const added = after
    .filter((task) => !before.some((old) => old.key === task.key))
    .map((task) => `${task.key} · ${task.title}`);
  const removed = before
    .filter((task) => !after.some((next) => next.key === task.key))
    .map((task) => `${task.key} · ${task.title}`);
  const changed = before.flatMap((old) => {
    const next = after.find((task) => task.key === old.key);
    if (!next) return [];
    return Object.keys(old)
      .filter(
        (key) =>
          key !== "key" && JSON.stringify(Reflect.get(old, key)) !== JSON.stringify(Reflect.get(next, key)),
      )
      .map((field) => ({ key: old.key, field }));
  });
  return { added, removed, changed };
}

export type DesignChanges = {
  tokens: string[];
  components: string[];
  screenshots: string[];
  spec: boolean;
};

function changedNames(before: readonly string[], after: readonly string[]) {
  const names = new Set([...before, ...after]);
  return [...names].filter((name) => before.includes(name) !== after.includes(name));
}

function findArtifact(artifacts: readonly ArtifactView[], kind: ArtifactView["content"]["kind"]) {
  return artifacts.find((artifact) => artifact.content.kind === kind)?.content;
}

export function designChanges(
  before: readonly ArtifactView[],
  after: readonly ArtifactView[],
): DesignChanges {
  const oldTokens = findArtifact(before, "tokens");
  const newTokens = findArtifact(after, "tokens");
  const tokenNames = new Set([
    ...(oldTokens?.kind === "tokens" ? Object.keys(oldTokens.value.used) : []),
    ...(newTokens?.kind === "tokens" ? Object.keys(newTokens.value.used) : []),
    ...(oldTokens?.kind === "tokens" ? oldTokens.value.proposed.map((token) => token.name) : []),
    ...(newTokens?.kind === "tokens" ? newTokens.value.proposed.map((token) => token.name) : []),
  ]);
  const tokens = [...tokenNames].filter((name) => {
    const oldValue =
      oldTokens?.kind === "tokens"
        ? (oldTokens.value.used[name] ?? oldTokens.value.proposed.find((token) => token.name === name))
        : undefined;
    const newValue =
      newTokens?.kind === "tokens"
        ? (newTokens.value.used[name] ?? newTokens.value.proposed.find((token) => token.name === name))
        : undefined;
    return JSON.stringify(oldValue) !== JSON.stringify(newValue);
  });

  const oldPrototype = findArtifact(before, "prototype");
  const newPrototype = findArtifact(after, "prototype");
  const componentNames = (prototype: typeof oldPrototype) =>
    prototype?.kind === "prototype"
      ? [
          ...prototype.value.components.created.map((component) => component.name),
          ...prototype.value.components.reused,
        ]
      : [];
  const components = changedNames(componentNames(oldPrototype), componentNames(newPrototype));

  const oldCheck = findArtifact(before, "design_check");
  const newCheck = findArtifact(after, "design_check");
  const oldScreenshots =
    oldCheck?.kind === "design_check"
      ? oldCheck.value.screenshots.map((screenshot) => `${screenshot.comparison_key}:${screenshot.sha256}`)
      : [];
  const newScreenshots =
    newCheck?.kind === "design_check"
      ? newCheck.value.screenshots.map((screenshot) => `${screenshot.comparison_key}:${screenshot.sha256}`)
      : [];
  const screenshotKeys = new Set([
    ...(oldCheck?.kind === "design_check"
      ? oldCheck.value.screenshots.map((screenshot) => screenshot.comparison_key)
      : []),
    ...(newCheck?.kind === "design_check"
      ? newCheck.value.screenshots.map((screenshot) => screenshot.comparison_key)
      : []),
  ]);
  const screenshots = [...screenshotKeys].filter((key) => {
    const oldValue = oldScreenshots.find((value) => value.startsWith(`${key}:`));
    const newValue = newScreenshots.find((value) => value.startsWith(`${key}:`));
    return oldValue !== newValue;
  });

  const oldSpec = findArtifact(before, "text");
  const newSpec = findArtifact(after, "text");
  return {
    tokens,
    components,
    screenshots: screenshots.map(comparisonName),
    spec: oldSpec?.kind === "text" && newSpec?.kind === "text" && oldSpec.value !== newSpec.value,
  };
}
