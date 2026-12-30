export function attemptReference(stage: string, task: string | null, number: number): string {
  return `${stage}~${task ?? "request"}~${number}`;
}
export function attemptHref(url: string, reference: string): string {
  const target = new URL(url);
  target.searchParams.set("attempt", reference);
  target.searchParams.delete("attemptId");
  return `${target.pathname}${target.search}${target.hash}`;
}
export const stageAnchor = (index: number) => `stage-${index}`;
export function stageHref(url: string, index: number): string {
  const target = new URL(url);
  target.searchParams.delete("attempt");
  target.searchParams.delete("attemptId");
  target.hash = stageAnchor(index);
  return `${target.pathname}${target.search}${target.hash}`;
}
