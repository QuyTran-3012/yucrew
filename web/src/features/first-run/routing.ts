import type { FirstRunView } from "@/lib/studio-client";

export function shouldOpenFirstRun(
  pathname: string,
  view: FirstRunView | null,
  alreadyOpened: boolean,
): boolean {
  return !!view && !alreadyOpened && pathname !== "/first-run" && view.mode === null && !view.closed;
}
